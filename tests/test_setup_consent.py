"""What each answer in setup does to the saved permissions, from a first setup to taking one back.

Synthetic repositories and terminals only: no provider CLI, no model, no network and no real personal file.
Every scripted answer names the question it was written for, and any other question fails the test. An answer can
therefore never reach a question that came to mean something else.
"""
from io import StringIO
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import initialize, onboarding, setup_consent, ui
from verrun.core import Blocked, load_config
from verrun.providers import SIGNED_IN

PROVIDERS = "Providers to use"
SUBSCRIPTION = "Use your existing subscriptions for this project"
CLAUDE = "Allow Verrun to use your Claude subscription for this project"
UNFINISHED = "This setup is not finished. What now?"
KEEP = "Keep or take back a permission?"
WRITE = "Write .verrun/verrun.local.toml?"
VIEWER = "Where should candidate diffs open?"
PERMISSION_QUESTIONS = (SUBSCRIPTION, CLAUDE, UNFINISHED, KEEP)

LOCAL_MODEL = ('[providers.local]\nendpoint = "http://127.0.0.1:11434/v1"\npermissions = "read-only"\n'
               'authentication = "local-loopback"\ndefault_model = "coder:7b"\n')
VIEWER_CHOSEN = '\n[display]\ndiff_viewer = "terminal"\n'


class Terminal(StringIO):
    def isatty(self):
        return True


def machine(*signed_in, used=("claude", "codex", "gemini")):
    """What survey reports for a machine where these CLIs are installed and signed in."""
    providers = {name: {"ok": False, "detail": f"Executable not found: {name}"} for name in ("codex", "claude", "gemini")}
    for name in signed_in:
        ready = "signed in" if name in {"codex", "claude"} else "model catalog available"
        providers[name] = {"ok": True, "version": "1.0.0", "path": f"/bin/{name}",
                           "sign_in": {"state": ready, "detail": "synthetic"}}
    return {"python": "3.13.0", "required": {"git": "/usr/bin/git"}, "providers": providers,
            "build": {"python3": "/usr/bin/python3", "java": {}}, "source_problem": None,
            "repository": {"commit": True, "tasks": False},
            "recommended": dict.fromkeys(("glow", "delta", "bat", "rg"), "/bin/tool"), "install_hint": None,
            "local_configuration": False, "pipelines": ["fast", "standard"], "subscription_confirmed": False,
            "claude_authorized": False, "used": list(used), "auth_checked": True, "display_problems": [],
            "credential_names_excluded": []}


class Owner:
    """Answers the questions it was told to expect, in order. An answer may be an exception, or be made on the spot."""

    def __init__(self, test, script):
        self.test, self.script, self.asked = test, list(script), []

    def __call__(self, question):
        question = " ".join(question.split())
        self.asked.append(question)
        self.test.assertTrue(self.script, f"one question too many: {question}")
        expected, answer = self.script.pop(0)
        self.test.assertIn(expected, question)
        answer = answer() if callable(answer) else answer
        if isinstance(answer, BaseException):
            raise answer
        return answer


class SetupCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root)
        self.shared = self.root / ".verrun/verrun.toml"
        self.local = self.root / onboarding.LOCAL_FILE

    def content(self):
        return self.local.read_bytes() if self.local.exists() else None

    def permissions(self):
        saved = load_config(self.shared)["verrun"]
        return tuple(bool(saved.get(name)) for name in ("subscription_confirmed", "claude_authorized"))

    def personal(self, *providers, subscription=False, claude=False, viewer=True):
        """Give the owner a personal file of their own, with every role on these providers (none: as shared)."""
        text = "# mine, and kept\n" + LOCAL_MODEL * ("local" in providers)
        self.local.write_text(text)
        if providers:
            text += "\n".join(onboarding.local_sections(load_config(self.shared), list(providers))[0]) + "\n"
        saved = {"subscription_confirmed": subscription, "claude_authorized": claude}
        text = onboarding.with_consents(text + VIEWER_CHOSEN * viewer, {k: v for k, v in saved.items() if v})
        self.local.write_text(text)
        self.local.chmod(0o640)
        return self.content()

    def setup(self, ask, *, signed_in=("codex", "claude", "gemini"), provider=None, cols=80, colour=False, said=None):
        """Run setup and return its exit code and everything it printed, the questions included. said: follow it live."""
        found, said = machine(*signed_in), [] if said is None else said
        if (used := load_config(self.shared)["providers"].get("local")) is not None:
            found["providers"]["local"] = {"ok": True, "version": "local API", "path": used["endpoint"],
                                           "sign_in": {"state": "model catalog available", "detail": "synthetic"}}

        def answered(question):
            said.append(question)
            return ask(question)

        environment = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **({} if colour else {"NO_COLOR": "1"})}
        with patch.dict(os.environ, environment, clear=True), \
                patch.object(sys, "stdout", Terminal() if colour else StringIO()), \
                patch("shutil.get_terminal_size", return_value=os.terminal_size((cols, 24))), \
                patch.object(onboarding, "survey", return_value=found), \
                patch.object(onboarding, "sign_in_status", side_effect=AssertionError("no CLI is asked here")):
            code = onboarding.setup(self.root, load_config(self.shared), ask=answered if ask else None,
                                    run=lambda *a, **k: self.fail(f"nothing may be started: {a}"),
                                    which=lambda name: None if name == "brew" else f"/bin/{name}",
                                    out=said.append, provider=provider)
        return code, "\n".join(said)

    def answer(self, *script, **options):
        """Run setup with exactly these questions and answers. Returns the exit code and the text on one line."""
        owner = Owner(self, script)
        code, said = self.setup(owner, **options)
        self.assertEqual(owner.script, [], "setup never asked this")
        return code, " ".join(said.split())

    def unsaved(self, answer):
        """An answer that first checks that nothing is written yet."""
        before = self.content()

        def check():
            self.assertEqual(self.content(), before, "something was written before the owner said so")
            return answer
        return check


class FirstSetupTest(SetupCase):
    def test_enter_changes_meaning_after_provider_selection_and_after_review(self):
        owner = Owner(self, [(PROVIDERS, ""), (SUBSCRIPTION, "yes"), (CLAUDE, " YES "),
                             (WRITE, self.unsaved("yes")), (VIEWER, "")])
        code, output = self.setup(owner, colour=True, cols=60)
        said = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", output).split())
        self.assertEqual((owner.script, code, self.permissions()), ([], 0, (True, True)), said)
        cursor = 0
        for step in ("Enter = all", "Claude needs both permissions", "type y or yes",
                     SUBSCRIPTION, "Enter = no cloud calls", CLAUDE, "Enter = no Claude calls",
                     "Type y or yes to save", WRITE, "Enter = discard changes",
                     VIEWER, "Saved permissions · subscription yes · Claude yes", "Setup complete"):
            with self.subTest(step):
                cursor = said.index(step, cursor) + len(step)

    def test_single_provider_gets_only_its_own_consent_guidance(self):
        code, said = self.answer((PROVIDERS, "codex"), (SUBSCRIPTION, "yes"), (WRITE, "yes"), (VIEWER, ""))
        self.assertEqual((code, self.permissions()), (0, (True, False)), said)
        self.assertIn("Saved permissions · subscription yes", said)
        self.assertNotIn("Claude needs both", said)
        self.assertNotIn("· Claude yes", said)
        self.assertNotIn("· Claude no", said)

    def test_a_new_owner_gives_each_permission_once_and_saves_once(self):
        code, said = self.answer((PROVIDERS, ""), (SUBSCRIPTION, "y"), (CLAUDE, "y"), (WRITE, self.unsaved("y")),
                                 (VIEWER, ""))
        self.assertEqual((code, self.permissions()), (0, (True, True)), said)

    def test_enter_yes_yes_does_not_save_a_setup_that_cannot_call_a_model(self):
        # The owner pressed Enter at the subscription question, then y at Claude and y at saving, and believed
        # that everything was ready. That last y saved a setup in which every cloud call was blocked.
        code, said = self.answer((PROVIDERS, ""), (SUBSCRIPTION, ""), (CLAUDE, "y"),
                                 (UNFINISHED, "y"), (UNFINISHED, self.unsaved("")),
                                 (SUBSCRIPTION, "y"), (WRITE, self.unsaved("y")), (VIEWER, ""))
        self.assertEqual((code, self.permissions()), (0, (True, True)), said)

    def test_an_unfinished_setup_is_saved_by_name_and_says_what_is_blocked(self):
        code, said = self.answer((PROVIDERS, ""), (SUBSCRIPTION, ""), (CLAUDE, "y"),
                                 (UNFINISHED, self.unsaved("save")), (VIEWER, "vscode"))
        self.assertEqual((code, self.permissions()), (1, (False, True)))
        self.assertIn("Claude, Codex and Gemini calls through Verrun will stay blocked until you give subscription "
                      "permission.", said)
        self.assertIn("⚠ Setup incomplete subscription use not confirmed", said)
        self.assertIn("Saved permissions · subscription no · Claude yes", said)
        # The next run asks for that one permission and nothing else.
        code, said = self.answer((SUBSCRIPTION, "y"))
        self.assertEqual((code, self.permissions()), (0, (True, True)), said)

    def test_stop_writes_nothing_and_undoes_the_permission_just_given(self):
        for script in ([(UNFINISHED, "stop")], [(UNFINISHED, "y"), (UNFINISHED, "yes"), (UNFINISHED, "n")]):
            with self.subTest(script=script):
                code, said = self.answer((PROVIDERS, ""), (SUBSCRIPTION, ""), (CLAUDE, "y"), *script)
                self.assertEqual((code, self.content()), (1, None))
                self.assertIn("✗ Setup aborted · nothing written to .verrun/verrun.local.toml", said)

    def test_enter_at_every_question_ends_and_leaves_the_starter_as_init_wrote_it(self):
        for providers, questions in (("", 3), ("claude", 4)):  # moved roles are something to save or leave
            with self.subTest(providers=providers):
                self.local.write_text(onboarding.starter_text(self.root))
                before, asked = self.content(), []

                def ask(question):
                    asked.append(question)
                    self.assertLessEqual(len(asked), 8, "setup keeps asking")
                    return providers if len(asked) == 1 else ""

                code, _ = self.setup(ask)
                self.assertEqual((code, self.content()), (1, before))
                self.assertEqual(sum(VIEWER not in " ".join(q.split()) for q in asked), questions)

    def test_a_second_no_after_back_is_taken_as_no(self):
        # Enter goes back once, for a slip. Going on forever would trap an owner who means no.
        code, _ = self.answer((PROVIDERS, ""), (SUBSCRIPTION, ""), (CLAUDE, "y"), (UNFINISHED, ""),
                              (SUBSCRIPTION, ""), (UNFINISHED, ""))
        self.assertEqual((code, self.content()), (1, None))

    def test_a_declined_write_saves_nothing(self):
        for answer in ("", "n"):
            code, said = self.answer((PROVIDERS, ""), (SUBSCRIPTION, "y"), (CLAUDE, "y"), (WRITE, answer))
            self.assertEqual((code, self.content()), (1, None), said)

    def test_a_personal_file_is_not_created_when_there_is_nothing_to_put_in_it(self):
        shared = self.shared.read_text() + "\n".join(onboarding.local_sections(load_config(self.shared), ["codex"])[0])
        self.shared.write_text(shared + "\n")
        code, said = self.answer((SUBSCRIPTION, ""), (VIEWER, ""), provider="codex")
        self.assertEqual((code, self.content()), (1, None), said)


class ReturningOwnerTest(SetupCase):
    def test_one_missing_permission_is_one_question_and_changes_one_line(self):
        for saved, question, name in (({"claude": True}, SUBSCRIPTION, "subscription_confirmed"),
                                      ({"subscription": True}, CLAUDE, "claude_authorized")):
            with self.subTest(name):
                before = self.personal(**saved).decode()
                code, said = self.answer((question, self.unsaved("y")))
                self.assertEqual((code, self.permissions()), (0, (True, True)), said)
                self.assertEqual([line for line in self.content().decode().splitlines()
                                  if line not in before.splitlines()], [f"{name} = true"])
                self.assertEqual(self.local.stat().st_mode & 0o777, 0o640)

    def test_with_everything_given_only_a_name_takes_a_permission_back(self):
        for answers, left in ((["subscription"], (False, True)), (["claude"], (True, False)),
                              (["both"], (False, False)), ([""], (True, True)), (["keep"], (True, True)),
                              (["y", "yes", "n"], (True, True))):
            with self.subTest(answers=answers):
                before = self.personal(subscription=True, claude=True)
                code, said = self.answer(*((KEEP, answer) for answer in answers))
                self.assertEqual((code, self.permissions()), (int(left != (True, True)), left), said)
                if left == (True, True):
                    self.assertEqual(self.content(), before)
                    self.assertIn("Consents unchanged. Nothing was written.", said)
                else:
                    self.assertIn("will stay blocked until you give", said)

    def test_an_unfinished_answer_is_not_saved_in_silence(self):
        given = [(SUBSCRIPTION, "y"), (CLAUDE, "")]
        for end, code, left in (([(UNFINISHED, "save")], 1, (True, False)), ([(UNFINISHED, "stop")], 1, (False, False)),
                                ([(UNFINISHED, ""), (CLAUDE, "y")], 0, (True, True))):
            with self.subTest(end=end):
                self.personal()
                result, said = self.answer(*given[:1], (CLAUDE, self.unsaved("")), *end)
                self.assertEqual((result, self.permissions()), (code, left), said)

    def test_only_a_permission_these_roles_lack_or_have_is_asked_about(self):
        """Every no or Enter: which permission questions come, for each kind of setup and each saved state."""
        both, none = {"subscription": True, "claude": True}, {}
        only_s, only_c = {"subscription": True}, {"claude": True}
        cases = (((), none, [SUBSCRIPTION, CLAUDE]), ((), only_s, [CLAUDE, KEEP]), ((), only_c, [SUBSCRIPTION, KEEP]),
                 ((), both, [KEEP]),
                 (("claude",), none, [SUBSCRIPTION, CLAUDE]), (("claude",), only_c, [SUBSCRIPTION, KEEP]),
                 (("codex",), none, [SUBSCRIPTION]), (("codex",), only_s, [KEEP]), (("codex",), both, [KEEP]),
                 (("local",), none, []), (("local",), both, [KEEP]),
                 (("local", "claude"), none, [SUBSCRIPTION, CLAUDE]), (("local", "codex"), none, [SUBSCRIPTION]),
                 (("local", "claude"), both, [KEEP]))
        for providers, saved, questions in cases:
            for answer in ("", "n"):
                with self.subTest(providers=providers, saved=saved, answer=answer):
                    before = self.personal(*providers, **saved)
                    self.answer(*((question, "" if question == KEEP else answer) for question in questions))
                    self.assertEqual(self.content(), before)

    def test_the_owner_knows_before_the_first_question_when_an_answer_is_saved(self):
        later, at_once = "Nothing is saved before you confirm it at the end.", "A finished setup is saved right away."
        for own, expected, other in ((False, later, at_once), (True, at_once, later)):
            with self.subTest(own=own):
                self.local.unlink(missing_ok=True)
                if own:
                    self.personal()
                seen = []

                def ask(question):
                    if SUBSCRIPTION in " ".join(question.split()):
                        seen.append(" ".join("\n".join(said).split()))
                    return ""

                said = []
                self.setup(ask, said=said)
                self.assertIn(expected, seen[0])
                self.assertNotIn(other, seen[0])

    def test_the_account_check_comes_only_with_the_subscription_question(self):
        account = "paid overages, purchased credits and extra usage are off"
        for providers, saved, expected in (((), {}, True), ((), {"subscription": True}, False),
                                           ((), {"subscription": True, "claude": True}, False),
                                           (("local",), {"subscription": True, "claude": True}, False)):
            with self.subTest(providers=providers, saved=saved):
                self.personal(*providers, **saved)
                _, said = self.setup(lambda question: "")
                self.assertEqual(account in " ".join(said.split()), expected)


class ProviderSwitchTest(SetupCase):
    def test_claude_alone_needs_both_permissions_and_neither_is_enough(self):
        for first, second, missing in (("", "y", SUBSCRIPTION), ("y", "", CLAUDE)):
            with self.subTest(missing=missing):
                self.local.unlink(missing_ok=True)
                code, said = self.answer((PROVIDERS, "claude"), (SUBSCRIPTION, first), (CLAUDE, second),
                                         (UNFINISHED, self.unsaved("")), (missing, "y"), (WRITE, "y"), (VIEWER, ""),
                                         signed_in=("claude",))
                self.assertEqual((code, self.permissions()), (0, (True, True)), said)
                self.assertIn("Claude calls through Verrun will stay blocked until you give", said)

    def test_a_local_model_is_chosen_without_a_word_about_permissions(self):
        self.local.write_text(LOCAL_MODEL + VIEWER_CHOSEN)
        code, said = self.answer((WRITE, "y"), signed_in=(), provider="local")
        self.assertEqual((code, self.permissions()), (0, (False, False)), said)

    def test_moving_to_a_provider_keeps_the_permissions_and_asks_nothing_about_them(self):
        for provider in ("codex", "local"):
            with self.subTest(provider):
                self.personal(subscription=True, claude=True)
                self.local.write_text(self.local.read_text() + LOCAL_MODEL)
                code, said = self.answer((WRITE, self.unsaved("y")), provider=provider)
                self.assertEqual((code, self.permissions()), (0, (True, True)), said)
                self.assertEqual({role["provider"] for role in load_config(self.shared)["roles"].values()}, {provider})
                self.assertIn("Saved, but not used by these roles:", said, "a permission that stays is not hidden")
                self.assertIn("Run setup without --provider to take", said)

    def test_roles_that_are_in_place_need_only_the_permission_itself(self):
        self.personal("codex")
        code, said = self.answer((SUBSCRIPTION, "y"), provider="codex")
        self.assertEqual((code, self.permissions()), (0, (True, False)), said)

    def test_the_claude_warning_is_for_roles_that_use_claude(self):
        warning = "Claude permission alone cannot enable them"
        for providers, script, expected in (((), [(SUBSCRIPTION, ""), (CLAUDE, "")], True),
                                            (("codex",), [(SUBSCRIPTION, "")], False)):
            with self.subTest(providers=providers):
                self.personal(*providers)
                _, said = self.answer(*script)
                self.assertEqual(warning in said, expected)
                self.assertEqual("Cloud calls are blocked" in said, expected, "one warning is enough for one provider")

    def test_a_local_model_is_never_listed_as_blocked(self):
        self.personal("local", "claude")
        _, said = self.answer((SUBSCRIPTION, ""), (CLAUDE, "y"), (UNFINISHED, "stop"))
        self.assertIn("⚠ Claude calls through Verrun will stay blocked until you give subscription permission.", said)


class SafetyTest(SetupCase):
    STATES = [{}, {"subscription": True}, {"claude": True}, {"subscription": True, "claude": True}]

    def test_yes_to_everything_never_takes_back_a_permission(self):
        """The same y in every state: it may give what is missing, and never costs a permission that was saved."""
        def yes(question):
            self.assertNotIn(UNFINISHED, " ".join(question.split()), "y to everything is a finished setup")
            return "" if any(text in " ".join(question.split()) for text in (PROVIDERS, VIEWER)) else "y"

        for providers in ((), ("claude",), ("codex",), ("local",), ("local", "claude")):
            for saved in self.STATES:
                with self.subTest(providers=providers, saved=saved):
                    self.personal(*providers, **saved)
                    before = self.permissions()
                    code, said = self.setup(yes)
                    self.assertEqual(code, 0, said)
                    self.assertTrue(all(after or not had for had, after in zip(before, self.permissions())),
                                    f"{before} became {self.permissions()}")

    def test_enter_and_no_change_nothing_whatever_is_saved(self):
        for answer in ("", "n"):
            for providers in ((), ("claude",), ("codex",), ("local",), ("local", "claude")):
                for saved in self.STATES:
                    with self.subTest(answer=answer, providers=providers, saved=saved):
                        before = self.personal(*providers, **saved)
                        self.setup(lambda question: answer)
                        self.assertEqual(self.content(), before)

    def test_ctrl_d_or_ctrl_c_at_any_question_saves_all_or_nothing(self):
        flows = {"first": (None, [(PROVIDERS, ""), (SUBSCRIPTION, "y"), (CLAUDE, "y"), (WRITE, "y"), (VIEWER, "")], 4),
                 "unfinished": (None, [(PROVIDERS, ""), (SUBSCRIPTION, ""), (CLAUDE, "y"), (UNFINISHED, "back"),
                                       (SUBSCRIPTION, "y"), (WRITE, "y"), (VIEWER, "")], 6),
                 "one missing": ({"claude": True, "viewer": False}, [(SUBSCRIPTION, "y"), (VIEWER, "")], 1),
                 "take back": ({"subscription": True, "claude": True, "viewer": False},
                               [(KEEP, "claude"), (VIEWER, "")], 1)}
        for name, (saved, script, written) in flows.items():
            for stop in range(len(script)):
                for error in (EOFError, KeyboardInterrupt):
                    with self.subTest(name, question=script[stop][0], error=error.__name__):
                        self.local.unlink(missing_ok=True)
                        before = self.personal(**saved) if saved is not None else None
                        with self.assertRaises(error):
                            self.answer(*script[:stop], (script[stop][0], error()))
                        self.assertEqual(self.content() != before, stop >= written)
                        load_config(self.shared)  # whatever is there is a complete file

    def test_without_a_terminal_nothing_is_asked_or_changed(self):
        for saved in (None, *self.STATES):
            with self.subTest(saved=saved):
                self.local.unlink(missing_ok=True)
                before = self.personal(**saved) if saved is not None else None
                code, said = self.setup(None)
                self.assertEqual(self.content(), before)
                self.assertEqual(code, 0 if saved == self.STATES[3] else 1, said)
                for question in PERMISSION_QUESTIONS:
                    self.assertNotIn(question, " ".join(said.split()))

    def test_an_edit_made_while_a_question_is_open_is_never_overwritten(self):
        def edit(answer):
            def write():
                self.local.write_text(self.local.read_text() + "# from another terminal\n")
                return answer
            return write

        for saved, script in (({"claude": True}, [(SUBSCRIPTION, edit("y"))]),
                              ({"subscription": True, "claude": True}, [(KEEP, edit("claude"))]),
                              ({}, [(SUBSCRIPTION, ""), (CLAUDE, "y"), (UNFINISHED, edit("save"))])):
            with self.subTest(saved=saved):
                before = self.personal(**saved)
                with self.assertRaisesRegex(Blocked, "changed while this command ran"):
                    self.answer(*script)
                self.assertEqual(self.content(), before + b"# from another terminal\n")

    def test_no_screen_is_wider_than_the_terminal(self):
        screens = {"unfinished": (None, [(PROVIDERS, ""), (SUBSCRIPTION, ""), (CLAUDE, "y"), (UNFINISHED, "x"),
                                         (UNFINISHED, "save"), (VIEWER, "")], {}),
                   "completed": (None, [(PROVIDERS, ""), (SUBSCRIPTION, "yes"), (CLAUDE, "yes"),
                                        (WRITE, "yes"), (VIEWER, "intellij")], {}),
                   "take back": ({"subscription": True, "claude": True}, [(KEEP, "both")], {}),
                   "one missing": ({"claude": True}, [(SUBSCRIPTION, "y")], {}),
                   "unused": ({"subscription": True, "claude": True}, [(WRITE, "y")], {"provider": "codex"})}
        for name, (saved, script, options) in screens.items():
            for cols in (60, 80, 120):
                for colour in (False, True):
                    with self.subTest(name, cols=cols, colour=colour):
                        self.local.unlink(missing_ok=True)
                        if saved is not None:
                            self.personal(**saved)
                        _, said = self.setup(Owner(self, script), cols=cols, colour=colour, **options)
                        wide = [line for line in re.sub(r"\x1b\[[0-9;]*m", "", said).splitlines()
                                if ui.visible_length(line) > cols
                                and not line.startswith("    ./verrun ")]  # a command to copy is never broken
                        self.assertEqual(wide, [])


class ReadingOnlySetupTest(SetupCase):
    """Without build checks, setup has one drafting model. Each answer means the same there as in other projects."""

    PROVIDERS = ("claude", "codex", "gemini")

    def setUp(self):
        super().setUp()
        self.shared.write_text(initialize.shared_text(self.root))

    def permissions(self):
        saved = initialize.load_project(self.root)["verrun"]
        return tuple(bool(saved.get(name)) for name in ("subscription_confirmed", "claude_authorized"))

    def personal(self, provider, *, subscription=False, claude=False):
        """A personal file of the owner's own, with the drafting model chosen."""
        saved = {"subscription_confirmed": subscription, "claude_authorized": claude}
        text = f'# mine, and kept\n[init]\nprovider = "{provider}"\nmodel = "synthetic-1"\n'
        self.local.write_text(onboarding.with_consents(text, {k: v for k, v in saved.items() if v}))
        return self.content()

    def setup(self, ask):
        said = []

        def answered(question):
            said.append(question)
            return ask(question)

        def signed_in(root, name, item):
            item["sign_in"] = {"state": SIGNED_IN, "detail": "synthetic"}

        with patch.dict(os.environ, {"NO_COLOR": "1"}), \
                patch.object(initialize, "installed", return_value={name: f"/bin/{name}" for name in self.PROVIDERS}), \
                patch.object(initialize, "check_sign_in", side_effect=signed_in), \
                patch.object(initialize, "model_choices", return_value={}), \
                patch.object(initialize, "prepare_settings"), \
                patch.object(initialize, "discover", return_value={"documents": {}}):  # both files exist: no Git needed
            code = initialize.context_setup(self.root, ask=answered, out=said.append,
                                            run=lambda *a, **k: self.fail(f"nothing may be started: {a}"))
        return code, "\n".join(said)

    def test_draft_setup_names_the_pending_permission_and_shows_what_was_saved(self):
        self.personal("claude", subscription=True)
        code, said = self.answer((CLAUDE, "yes"), (WRITE, self.unsaved("yes")))
        self.assertEqual((code, self.permissions()), (0, (True, True)), said)
        self.assertIn("Your subscription permission is saved and stays", said)
        self.assertNotIn("Claude needs both", said)
        self.assertIn("Type y or yes to save", said)
        self.assertIn("Saved permissions · subscription yes · Claude yes", said)

    def test_yes_to_everything_gives_what_is_missing_and_takes_nothing_back(self):
        for provider in self.PROVIDERS:
            for saved in SafetyTest.STATES:
                with self.subTest(provider=provider, saved=saved):
                    self.personal(provider, **saved)
                    before = self.permissions()
                    code, said = self.setup(lambda question: "y")
                    self.assertEqual(self.permissions(), (True, before[1] or provider == "claude"), said)
                    self.assertEqual(code, 0, said)

    def test_enter_and_no_never_give_or_take_back_a_permission(self):
        for answer in ("", "n"):
            for provider in self.PROVIDERS:
                for saved in SafetyTest.STATES:
                    with self.subTest(answer=answer, provider=provider, saved=saved):
                        before = self.personal(provider, **saved)
                        # y to the review: a change nobody asked for would be written here, not hidden by a last Enter.
                        self.setup(lambda question: "y" if WRITE in " ".join(question.split()) else answer)
                        self.assertEqual(self.content(), before)

    def test_only_what_the_drafting_model_lacks_is_asked_about(self):
        for provider, saved, questions in (("claude", {}, [SUBSCRIPTION, CLAUDE]), ("codex", {}, [SUBSCRIPTION]),
                                           ("claude", {"subscription": True}, [CLAUDE]),
                                           ("claude", {"claude": True}, [SUBSCRIPTION]),
                                           ("codex", {"claude": True}, [SUBSCRIPTION])):
            with self.subTest(provider=provider, saved=saved):
                before = self.personal(provider, **saved)
                code, _ = self.answer(*((question, "y") for question in questions), (WRITE, self.unsaved("y")))
                self.assertEqual(code, 0)
                self.assertTrue(self.content().startswith(before.split(b"[verrun]")[0]), "the other lines are kept")

    def test_a_permission_is_taken_back_by_name_and_only_after_the_review(self):
        for name, left in (("subscription", (False, True)), ("claude", (True, False)), ("both", (False, False))):
            with self.subTest(name):
                before = self.personal("claude", subscription=True, claude=True)
                self.answer((KEEP, name), (WRITE, ""))
                self.assertEqual(self.content(), before, "Enter at the review keeps the permission")
                code, said = self.answer((KEEP, name), (WRITE, self.unsaved("y")))
                self.assertEqual(self.permissions(), left)
                self.assertEqual(self.content().count(b"= false"), left.count(False), "the refusal stays in the file")
                self.assertEqual(code, 1, said)

    def test_after_a_no_a_saved_permission_can_still_be_taken_back(self):
        self.personal("claude", subscription=True)
        self.answer((CLAUDE, "n"), (KEEP, "subscription"), (WRITE, "y"))
        self.assertEqual(self.permissions(), (False, False))

    def test_a_permission_changed_in_another_terminal_is_never_overwritten(self):
        def elsewhere(answer, **changes):
            def write():
                self.local.write_text(onboarding.with_consents(self.local.read_text(), changes))
                return answer
            return write

        both = {"subscription": True, "claude": True}
        for saved, script, left in (
                ({}, [(SUBSCRIPTION, elsewhere("y", claude_authorized=False)), (CLAUDE, "y"), (WRITE, "y")],
                 (False, False)),
                ({"subscription": True}, [(CLAUDE, elsewhere("y", subscription_confirmed=False)), (WRITE, "y")],
                 (False, False)),
                (both, [(KEEP, elsewhere("claude", subscription_confirmed=False)), (WRITE, "y")], (False, True)),
                (both, [(KEEP, "subscription"), (WRITE, elsewhere("y", claude_authorized=False))], (True, False)),
                (both, [(KEEP, elsewhere("keep", claude_authorized=False))], (True, False))):
            with self.subTest(saved=saved, questions=[question for question, _ in script]):
                self.personal("claude", **saved)
                if script[-1][0] == WRITE:
                    with self.assertRaisesRegex(Blocked, "changed while this command ran"):
                        self.answer(*script)
                else:
                    code, said = self.answer(*script)
                    self.assertEqual(code, 1, "the status is what the file says now")
                    self.assertIn("consent missing", said)
                self.assertEqual(self.permissions(), left)


class RulesTest(unittest.TestCase):
    """The decisions on their own, without a repository or a terminal."""

    def test_what_a_set_of_providers_lacks(self):
        subscription, claude = "subscription_confirmed", "claude_authorized"
        cases = ((["local"], {}, []), (["codex"], {}, [subscription]), (["gemini", "local"], {}, [subscription]),
                 (["claude"], {}, [subscription, claude]), (["claude", "local"], {subscription: True}, [claude]),
                 (["claude", "codex"], {claude: True}, [subscription]), (["codex"], {claude: True}, [subscription]),
                 (["claude", "codex", "gemini"], {subscription: True, claude: True}, []),
                 ([], {}, [subscription]))  # nothing known about the roles is no reason to need no permission
        for providers, settings, expected in cases:
            with self.subTest(providers=providers, settings=settings):
                self.assertEqual(setup_consent.missing(settings, providers), expected)

    def test_a_missing_claude_permission_blocks_claude_and_nobody_else(self):
        text = setup_consent.blocked(["claude_authorized"], ["claude", "codex", "local"])
        self.assertIn("Claude calls", text)
        self.assertNotIn("Codex", text)
        self.assertNotIn("subscription", text)


if __name__ == "__main__":
    unittest.main()
