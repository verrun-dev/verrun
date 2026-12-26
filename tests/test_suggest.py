"""verrun suggest makes one model call, and shows only the suggestions whose evidence the controller found.

The repository is the fixture in fixtures/python-project and the provider is simulated: it records every start
and answers what the test gives it. Git is real. No model is called.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "src"))

import test_fast_flow as fast
from isolated_git import isolated_git
from verrun import main as app
from verrun import progress, suggest
from verrun.core import Blocked
from verrun.prompts import prompt_hashes
from verrun.providers import AgentResult, ProcessFailure, ProcessResult, SUBSCRIPTION_MISSING

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
QUOTE = "def double(a):"


def suggestion(**changes):
    """A suggestion that holds in the fixture: a quote that is in src/calc.py once, and a file under src/."""
    return {"kind": "improvement", "title": "Reject a text given to double",
            "evidence": [{"file": "src/calc.py", "quote": QUOTE, "commit": ""}],
            "benefit": "A caller that passes a text gets an error instead of a repeated text.",
            "verification": "A unit test that double('a') raises TypeError.",
            "files": ["src/calc.py"],
            "request": "Reject a text given to double\n\ndouble('ab') returns 'abab'. It should raise TypeError.",
            **changes}


class Provider:
    """The provider of one command: every check and every start is counted, and nothing is started."""

    def __init__(self, answer):
        self.answer, self.ready_calls, self.calls = answer, 0, []

    def ready(self, model, cwd):
        self.ready_calls += 1

    def invoke(self, role, model, prompt, cwd, schema):
        cwd = Path(cwd)
        self.calls.append({"role": role, "model": model, "prompt": prompt,
                           "files": sorted(path.relative_to(cwd).as_posix() for path in cwd.rglob("*") if path.is_file()),
                           "schema": json.loads(Path(schema).read_text())})
        progress.say(f"[CODEX/{role}] starting")  # as the real provider says while it runs
        answer = self.answer(cwd) if callable(self.answer) else self.answer
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, AgentResult):
            return answer
        return AgentResult(ProcessResult(["codex", "exec"], 0, 2.0, "", ""), answer, model["model"], {}, None)


class Suggest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(isolated_git(Path(folder.name).resolve() / "home"))
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        (self.root / "docs").mkdir()
        (self.root / "docs/empty.txt").write_text("not a file of the workspace\n")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-qm", "calc as the owner wrote it")
        (self.root / "src/calc.py").write_text((self.root / "src/calc.py").read_text() + "\n# a note\n")
        self.git("commit", "-qam", "fix: Note what double does")
        self.assertEqual((self.root / "src/calc.py").read_text().count(QUOTE), 1)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def suggest(self, answer, *argv):
        """The command with a simulated provider: (exit code, what was printed, the provider)."""
        self.provider = answer if isinstance(answer, Provider) else Provider(answer)
        out, self.said = StringIO(), StringIO()
        with patch("verrun.main.Providers", return_value=self.provider), redirect_stdout(out), \
                redirect_stderr(self.said if "--json" in argv else out):
            code = app.main(["suggest", "--subscription-only", *argv], self.root)
        return code, out.getvalue()

    def answered(self, *items, report="Read the code and the tests."):
        return {"report": report, "suggestions": list(items)}

    def records(self):
        return sorted((self.root / ".verrun/local/suggest").glob("*/result.json"))

    def record(self):
        found, = self.records()
        return json.loads(found.read_text())


class ArgumentsTest(Suggest):
    def test_an_unknown_type_or_an_unusable_folder_is_refused_before_anything_is_checked_or_called(self):
        for argv, message in ((["chore"], "Unknown type 'chore'"), (["--path", "no-such-folder"], "is not a folder"),
                              (["--path", "../calc"], "is not a folder"), (["--path", "src/calc.py"], "is not a folder"),
                              (["--path", "/tmp"], "is not a folder"), (["--path", "."], "is not a folder"),
                              (["bug", "--path", "docs"], "no source file of the workspace is in that folder")):
            with self.subTest(argv):
                with self.assertRaisesRegex(Blocked, message):
                    self.suggest(self.answered(suggestion()), *argv)
                self.assertEqual((self.provider.ready_calls, self.provider.calls), (0, []))
                self.assertFalse((self.root / ".verrun/local/suggest").exists(), "nothing was recorded")

    def test_without_consent_the_usual_message_is_given_and_no_call_starts(self):
        started, out = [], StringIO()
        with patch("verrun.providers.Providers.invoke", side_effect=lambda *a: started.append(a)), \
                patch("verrun.providers.run_process", side_effect=AssertionError("a CLI was started")), \
                redirect_stdout(out), redirect_stderr(out):
            code = app.main(["suggest", "bug", "--path", "src"], self.root)
        self.assertEqual(code, app.STOPPED)
        for part in ("[VERRUN] Verrun setup required", app.SUBSCRIPTION_REASON, " setup\n",
                     "suggest bug --path src", "No model call was started."):
            self.assertIn(part, out.getvalue())
        self.assertEqual(started, [])
        self.assertFalse((self.root / ".verrun/local/suggest").exists())

    def test_claude_as_the_refiner_needs_the_authorization_a_task_needs(self):
        config = self.root / ".verrun/verrun.toml"
        config.write_text(config.read_text() + '\n[roles.refiner]\nprovider = "claude"\nmodel = "claude-opus-5-5"\n')
        out = StringIO()
        with patch("verrun.providers.Providers.invoke", side_effect=AssertionError("a model was called")), \
                patch("verrun.providers.run_process", side_effect=AssertionError("a CLI was started")), \
                redirect_stdout(out), redirect_stderr(out):
            code = app.main(["suggest", "--subscription-only"], self.root)
        self.assertEqual(code, app.STOPPED)
        self.assertIn("Claude is configured for refiner, but this project has no saved authorization", out.getvalue())
        self.assertIn("No model call was started.", out.getvalue())

    def test_the_provider_refuses_a_call_without_consent_also_when_asked_directly(self):
        from verrun.core import load_config
        from verrun.providers import Providers
        cfg = load_config(self.root / ".verrun/verrun.toml")
        with patch("verrun.providers.run_process", side_effect=AssertionError("a CLI was started")):
            with self.assertRaises(Blocked) as refused:
                suggest.search(self.root, cfg, self.root / ".verrun/local", Providers(cfg, subscription=False, claude=False),
                               None, suggest.arguments(self.root, cfg, None, None))
        self.assertEqual(str(refused.exception), SUBSCRIPTION_MISSING)
        self.assertFalse((self.root / ".verrun/local/suggest").exists())

    def test_history_reads_a_commit_without_a_message_and_a_folder_with_other_letters(self):
        (self.root / "src/kjøring").mkdir()
        (self.root / "src/kjøring/a.py").write_text("A = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "fix: Kjøring")
        self.git("commit", "-q", "--allow-empty", "--allow-empty-message", "-m", "")
        head = self.git("rev-parse", "HEAD~1")
        code, output = self.suggest(self.answered(suggestion(
            files=["src/kjøring/a.py"], evidence=[{"file": "", "quote": "", "commit": head}])), "--path", "src/kjøring")
        self.assertEqual(code, 0, output)
        self.assertIn("1. Reject a text given to double", output)
        self.assertIn("1 src/kjøring/a.py", self.provider.calls[0]["prompt"])

    def test_a_copy_that_cannot_be_made_leaves_nothing_behind_and_calls_nothing(self):
        (self.root / "src/link.py").symlink_to("/etc/hosts")
        with self.assertRaises(Blocked):
            self.suggest(self.answered(suggestion()))
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(list((self.root / ".verrun/local/suggest").iterdir()), [])

    def test_a_provider_that_said_it_refuses_calls_is_not_called(self):
        earlier = self.root / ".verrun/local/suggest/earlier"
        earlier.mkdir(parents=True)
        (earlier / "result.json").write_text(json.dumps({
            "provider": "codex", "finished_at": "2026-12-16T10:00:00Z",
            "quota": {"status": "rejected", "resets_at": int(time.time()) + 3600}}))
        with self.assertRaisesRegex(Blocked, "Codex has said that it refuses calls until .* No model call was started"):
            self.suggest(self.answered(suggestion()))
        self.assertEqual(self.provider.calls, [])


class InteractiveTest(Suggest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {key: "" for key in progress.CI_VARIABLES}))

    def test_missing_consent_is_one_json_document_or_plain_ci_text(self):
        for flags, environment in [(["--json"], {"TERM": "xterm"}), ([], {"CI": "1"})]:
            out = StringIO()
            with self.subTest(flags=flags), patch.object(out, "isatty", return_value=True), redirect_stdout(out), \
                    patch.dict(os.environ, environment), patch.object(app, "Providers") as provider:
                self.assertEqual(app.main(["suggest", *flags], self.root), app.STOPPED)
                provider.assert_not_called()
                text = out.getvalue()
                self.assertNotIn("\x1b", text)
                if flags:
                    found = json.loads(text)
                    self.assertEqual((found["failure"], found["calls"], found["suggestions"]),
                                     (app.SUBSCRIPTION_REASON, 0, []))
                else:
                    self.assertIn("Suggest incomplete", text)

    def test_ci_does_not_wait_for_an_answer_even_with_a_terminal(self):
        with patch.dict(os.environ, {"CI": "true"}), patch.object(app, "at_terminal", return_value=True), \
                patch("builtins.input", side_effect=AssertionError("CI cannot answer")):
            code, output = self.suggest(self.answered(suggestion()))
        self.assertEqual(code, 0, output)
        self.assertIn("Nothing was registered or started.", output)

    def test_choice_starts_the_displayed_request_as_one_argument_with_normal_consent(self):
        request = "--auto\n\nKeep the title literal and ask before spending calls."
        provider = Provider(self.answered(suggestion(), suggestion(title="Second choice", request=request, kind="bug")))
        provider.subscription = True
        provider.claude = True
        with patch.object(app, "at_terminal", return_value=True), patch("builtins.input", side_effect=["3", "2", ""]) as ask, \
                patch.object(app, "model_confirm", return_value=False) as consent:
            code, output = self.suggest(provider)
        self.assertEqual(code, 0, output)
        self.assertEqual(ask.call_count, 3)
        self.assertIn("--auto", ask.call_args.args[0])
        self.assertIn("[y/N]", ask.call_args.args[0])
        self.assertIn("2. Second choice", output)
        self.assertIn("Selected task 2", output)
        self.assertIn("F001 · registered", output)
        self.assertIn("No model was called.", output)
        self.assertEqual(len(provider.calls), 1)
        consent.assert_called_once()
        self.assertEqual(consent.call_args.args[1], "start")
        task = self.root / ".verrun/local/tasks/F001"
        self.assertEqual(json.loads((task / "intake.json").read_text())["kind"], "bug")
        self.assertIn(request, (task / "SPEC.md").read_text())

    def test_only_an_explicit_yes_selects_auto_for_the_ordinary_new_command(self):
        for number, (answer, automatic) in enumerate([("yes", True), ("n", False)], 1):
            request = f"--max-calls {number}\n\nKeep the selected request literal."
            provider = Provider(self.answered(suggestion(kind="bug", request=request)))
            provider.subscription = provider.claude = True
            with self.subTest(answer=answer), patch.object(app, "at_terminal", return_value=True), \
                    patch("builtins.input", side_effect=["1", answer]), patch.object(app, "start", return_value=0) as start:
                code, output = self.suggest(provider, "--authorize-claude")
                self.assertEqual(code, 0, output)
                start.assert_called_once()
                args, auto = start.call_args.args[4], start.call_args.args[-1]
                self.assertEqual((args.kind, args.description, args.max_calls), ("bug", request, None))
                self.assertTrue(args.subscription_only and args.authorize_claude)
                self.assertEqual(args.auto, automatic)
                self.assertEqual(isinstance(auto, app.Auto), automatic)
                self.assertEqual(len(provider.calls), 1)

    def test_interruption_at_auto_question_never_registers_the_selection(self):
        with patch.object(app, "at_terminal", return_value=True), patch.object(app, "register") as register, \
                patch("builtins.input", side_effect=["1", EOFError()]):
            code, output = self.suggest(self.answered(suggestion()))
        self.assertEqual(code, 130, output)
        self.assertIn("Suggest aborted", output)
        register.assert_not_called()

    def test_enter_or_repeated_invalid_input_never_registers_a_task(self):
        for answers, expected in [([""], 0), (["4", "y", "0"], 1)]:
            with self.subTest(answers=answers), patch.object(app, "at_terminal", return_value=True), \
                    patch("builtins.input", side_effect=answers), patch.object(app, "register") as register:
                code, output = self.suggest(self.answered(*(suggestion(title=str(i)) for i in range(4))))
                self.assertEqual(code, expected, output)
                self.assertIn("Nothing was registered or started.", output)
                self.assertEqual(len(self.provider.calls), 1)
                register.assert_not_called()

    def test_json_pipe_and_empty_results_never_prompt(self):
        for tty, flags in ((True, ["--json"]), (False, []), (True, [])):
            with self.subTest(tty=tty, flags=flags), patch.object(app, "at_terminal", return_value=tty), \
                    patch("builtins.input", side_effect=AssertionError("unexpected input")):
                answer = self.answered() if tty and not flags else self.answered(suggestion())
                code, output = self.suggest(answer, *flags)
                self.assertEqual(code, 0, output)
                self.assertNotIn("\x1b", output)
                if flags:
                    self.assertEqual(len(json.loads(output)["suggestions"]), 1)


class OneCallTest(Suggest):
    def test_prompt_for_is_the_complete_prompt_sent_once_with_the_analysis_contract(self):
        from verrun.core import load_config

        (self.root / "AGENTS.md").write_text("a " * suggest.AGENTS_LIMIT + "beyond the limit", encoding="utf-8")
        cfg = load_config(self.root / ".verrun/verrun.toml")
        prompt = suggest.prompt_for(self.root, cfg, self.root / ".verrun/local", "improvement", "src")
        code, output = self.suggest(self.answered(), "improvement", "--path", "src")
        self.assertEqual(code, 0, output)
        call, = self.provider.calls
        self.assertEqual(call["prompt"], prompt)
        analysis = call["schema"]["properties"]["suggestions"]["items"]["properties"]["analysis"]
        self.assertEqual(prompt.count(analysis["description"]), 1)
        self.assertIn(f"The RED selector is {cfg['quality']['red']['suite']}.", prompt)
        self.assertIn(f"Pipelines: {', '.join(cfg['pipelines'])}.", prompt)
        self.assertEqual(prompt.count("fast has no plan stage"), 1)
        self.assertNotIn("standard has no plan stage", prompt)
        self.assertIn(f"AGENTS.md was cut at {suggest.AGENTS_LIMIT} bytes", prompt)
        self.assertNotIn("beyond the limit", prompt)

    def test_a_suggestion_that_holds_is_shown_with_its_evidence_and_the_command_that_starts_it(self):
        code, output = self.suggest(self.answered(suggestion()), "improvement", "--path", "src")
        self.assertEqual(code, 0, output)
        line = (self.root / "src/calc.py").read_text().splitlines().index(QUOTE) + 1
        for part in (f"Verrun suggest · {self.root.name}", "improvement suggestions in src/", "with a clean working tree.",
                     "One model call was made (Codex gpt-6.2-sol).", "1. Reject a text given to double  [improvement]",
                     f"Evidence      src/calc.py:{line} · {QUOTE}", "Benefit       A caller that passes a text",
                     "Verification  A unit test that double('a') raises TypeError.",
                     "Files         src/calc.py",
                     "new improvement 'Reject a text given to double", "Nothing was registered or started."):
            self.assertIn(part, output)
        self.assertIn(self.git("rev-parse", "HEAD")[:9], output)
        call, = self.provider.calls
        self.assertEqual((call["role"], call["model"]["provider"], call["model"]["model"], call["model"]["effort"]),
                         ("refiner", "codex", "gpt-6.2-sol", "high"), "the refiner's provider, model and effort")
        self.assertEqual(call["files"], [".gitignore", "README.md", "src/calc.py", "tests/test_calc.py"],
                         "the whole workspace, and nothing of Git, also when a folder is named")
        for part in ("Limit every suggestion to the folder src/", "every one of kind improvement",
                     "fix: Note what double does", "1 src/calc.py", "Known tasks:\n(none)"):
            self.assertIn(part, call["prompt"])
        self.assertEqual(call["schema"], suggest.SCHEMA)

    def test_after_a_search_the_repository_is_as_it_was_and_one_record_is_kept(self):
        before = self.git("status", "--short", "--ignored"), self.git("rev-parse", "HEAD")
        code, output = self.suggest(self.answered(suggestion()))
        self.assertEqual(code, 0, output)
        self.assertEqual((self.git("status", "--short", "--ignored"), self.git("rev-parse", "HEAD")),
                         ("!! .verrun/local/", before[1]))
        self.assertEqual(before[0], "")
        record = self.record()
        self.assertEqual((record["stage"], record["role"], record["provider"], record["suggestions"],
                          record.get("unfinished"), record.get("failure")), ("suggest", "refiner", "codex", 1, None, None))
        run, = (self.root / ".verrun/local/suggest").iterdir()
        self.assertEqual(sorted(path.name for path in run.iterdir()),
                         ["answer.json", "result.json", "schema.json", "stderr.log", "stdout.log"],
                         "the record, the logs and the answer: the copy the model read is removed")
        self.assertEqual(sorted(path.name for path in (self.root / ".verrun/local").iterdir()), ["suggest"],
                         "no task was registered, and no task folder was made")

    def test_no_suggestions_is_a_valid_answer(self):
        code, output = self.suggest(self.answered())
        self.assertEqual(code, 0, output)
        self.assertIn("No suggestions. That is a valid answer", output)
        self.assertEqual((len(self.provider.calls), self.record()["suggestions"]), (1, 0))

    def test_uncommitted_changes_are_said_and_the_model_reads_them(self):
        (self.root / "README.md").write_text("changed and not committed\n")
        code, output = self.suggest(lambda cwd: self.answered(report=(cwd / "README.md").read_text()))
        self.assertEqual(code, 0, output)
        self.assertIn("with uncommitted changes in the working tree.", output)
        run, = (self.root / ".verrun/local/suggest").iterdir()
        self.assertEqual(json.loads((run / "answer.json").read_text())["report"], "changed and not committed\n")

    def test_an_answer_that_cannot_be_used_a_failed_provider_and_a_timeout_each_cost_exactly_one_call(self):
        failed = AgentResult(ProcessResult(["codex", "exec"], 1, 2.0, "", "internal error"), None, None, {}, None)
        for what, answer, said in (
                ("no report", {"suggestions": []}, "Missing agent report"),
                ("no list", {"report": "x", "suggestions": "none"}, "The answer has no list of suggestions"),
                ("a failed provider", failed, "refiner: process_error"),
                ("a provider that reports an error",
                 AgentResult(ProcessResult(["codex"], 0, 2.0, "", ""), None, None, {}, None, "no structured result"),
                 "refiner: process_error"),
                ("a timeout", ProcessFailure("timeout", "CODEX/refiner"), "the call ran out of time"),
                ("a write to the copy", lambda cwd: (cwd / "new.txt").write_text("x") and self.answered(),
                 "Agent wrote to its read-only review snapshot")):
            with self.subTest(what):
                self.setUp()
                code, output = self.suggest(answer)
                self.assertEqual((code, len(self.provider.calls)), (1, 1), output)
                self.assertIn(f"No suggestions: {said}", output)
                self.assertIn("✗ Suggest aborted · The call was used and no other was made.", output)
                self.assertIn("Record  .verrun/local/suggest/", output)
                self.assertNotIn("1. ", output)
                record = self.record()
                self.assertTrue(record["failure"], "the one call is recorded with why it failed")
                self.assertNotIn("unfinished", record)

    def test_a_credential_in_the_answer_is_not_saved(self):
        secret = "sk-" + "a1" * 12
        code, output = self.suggest(self.answered(report=f"token {secret}"))
        self.assertEqual(code, 0, output)
        run, = (self.root / ".verrun/local/suggest").iterdir()
        for path in run.iterdir():
            self.assertNotIn(secret, path.read_text(), path.name)


class SafeStepTest(Suggest):
    def test_what_must_come_first_and_when_to_stop_is_shown_and_given_to_the_refiner_as_a_lead(self):
        step = suggestion(first="A test that records double('ab').", stop="Another module passes a text on purpose.")
        code, output = self.suggest(self.answered(step))
        self.assertEqual(code, 0, output)
        for part in ("Do first      A test that records double('ab').", "Stop if       Another module passes a text"):
            self.assertIn(part, output)
        lead = suggest.leads({**step, "evidence": ["src/calc.py:4"]})
        self.assertIn("Do first: A test that records double('ab').\nStop if: Another module", lead)
        self.assertLessEqual({"first", "stop"}, set(suggest.SUGGESTION["required"]))
        prompt = self.provider.calls[0]["prompt"]
        for part in ("most benefit for the least risk first", "never fill it up to the limit",
                     "Keep a bug fix, which changes behaviour, apart from a refactor"):
            self.assertIn(part, prompt)

    def test_an_answer_without_them_is_shown_as_before_and_an_unusable_one_is_dropped(self):
        _, output = self.suggest(self.answered(suggestion(), suggestion(title="Broken", stop=3)))
        self.assertIn("1. Reject a text given to double", output)
        self.assertNotIn("Do first", output)
        self.assertNotIn("Stop if", output)
        self.assertIn("suggestion 2: its stop is not text", output)


class CheckedTest(Suggest):
    def dropped(self, item, reason, *argv):
        code, output = self.suggest(self.answered(item, suggestion(title="The one that holds")), *argv)
        self.assertEqual(code, 0, output)
        self.assertIn("1 suggestion dropped, because the controller could not confirm them:", output)
        self.assertIn(f"suggestion 1: {reason}", output)
        self.assertIn("1. The one that holds", output)
        self.assertNotIn("2. ", output)
        self.assertEqual(len(self.provider.calls), 1)

    def test_a_suggestion_of_another_type_is_dropped_when_a_type_was_asked_for(self):
        self.dropped(suggestion(kind="bug"), "its kind is bug, and improvement was asked for", "improvement")
        self.dropped(suggestion(kind="chore"), "its kind 'chore' is not a task kind")

    def test_a_suggestion_outside_the_folder_is_dropped_when_a_folder_was_asked_for(self):
        self.dropped(suggestion(files=["src/calc.py", "tests/test_calc.py"]),
                     "it expects to change 'tests/test_calc.py', outside src/", "--path", "src")

    def test_evidence_outside_the_folder_alone_is_not_enough_for_it(self):
        inside = suggestion(files=["tests/test_calc.py"], title="The one that holds",
                            evidence=[{"file": "tests/test_calc.py", "quote": "def test_double(self):", "commit": ""}])
        code, output = self.suggest(self.answered(suggestion(files=["tests/test_calc.py"]), inside), "--path", "tests")
        self.assertIn("suggestion 1: none of its evidence is a file in tests/ or a commit that touched it", output)
        self.assertIn("1. The one that holds", output)

    def test_a_credential_at_the_cut_of_a_reason_leaves_no_part_of_itself(self):
        token = "ghp_" + "a1B2" * 9
        for fields in ({"files": ["x" * 185 + " " + token]},
                       {"evidence": [{"file": "x" * 185 + " " + token, "quote": "x", "commit": ""}]},
                       {"kind": "y" * 30 + " " + token},
                       {"evidence": [{"file": "", "quote": "", "commit": "z" * 30 + " " + token}]}):
            with self.subTest(next(iter(fields))):
                code, output = self.suggest(self.answered(suggestion(**fields)))
                self.assertIn("suggestion 1: ", output)
                self.assertNotIn("ghp_", output)

    def test_evidence_that_is_not_there_drops_the_suggestion(self):
        head = self.git("rev-parse", "HEAD")
        for what, evidence, reason in (
                ("a file that is not in the workspace", [{"file": "src/none.py", "quote": "x", "commit": ""}],
                 "the file 'src/none.py' is not in the workspace"),
                ("a file outside the workspace", [{"file": "docs/empty.txt", "quote": "not a file", "commit": ""}],
                 "the file 'docs/empty.txt' is not in the workspace"),
                ("a path out of the repository", [{"file": "../calc/src/calc.py", "quote": QUOTE, "commit": ""}],
                 "the file '../calc/src/calc.py' is not in the workspace"),
                ("a quote that is not in the file", [{"file": "src/calc.py", "quote": "def triple(", "commit": ""}],
                 "the quote from 'src/calc.py' is not in that file exactly once"),
                ("a quote that is there twice", [{"file": "src/calc.py", "quote": "def ", "commit": ""}],
                 "the quote from 'src/calc.py' is not in that file exactly once"),
                ("an empty quote", [{"file": "src/calc.py", "quote": " ", "commit": ""}],
                 "the quote from 'src/calc.py' is not in that file exactly once"),
                ("a commit that does not exist", [{"file": "", "quote": "", "commit": "0123456789abcdef"}],
                 "the commit '0123456789abcdef' does not exist"),
                ("an option where a commit should be", [{"file": "", "quote": "", "commit": "--all"}],
                 "the commit '--all' does not exist"),
                ("a file and a commit at once", [{"file": "src/calc.py", "quote": QUOTE, "commit": head}],
                 "an evidence item is neither a file with a quote nor a commit"),
                ("documentation alone", [{"file": "README.md", "quote": "# calc", "commit": ""}],
                 "none of its evidence is code, a test or a commit"),
                ("no evidence", [], "it has no evidence")):
            with self.subTest(what):
                self.dropped(suggestion(evidence=evidence), reason)

    def test_a_commit_is_evidence_and_is_shown_with_its_subject(self):
        head = self.git("rev-parse", "HEAD")
        code, output = self.suggest(self.answered(suggestion(
            evidence=[{"file": "README.md", "quote": "# calc", "commit": ""}, {"file": "", "quote": "", "commit": head}])),
            "--path", "src")
        self.assertEqual(code, 0, output)
        self.assertIn("Evidence      README.md:1 · # calc", output)
        self.assertIn(f"Evidence      commit {head[:7]}", output)
        self.assertIn("fix: Note what double does", output)
        self.assertNotIn("dropped", output)

    def test_files_that_are_no_repository_paths_and_texts_that_cannot_be_shown_drop_the_suggestion(self):
        self.dropped(suggestion(files=["../outside.py"]), "the file '../outside.py' it expects to change is not a "
                                                           "plain repository path")
        self.dropped(suggestion(files=["docs/new.txt"]), "the file 'docs/new.txt' it expects to change is outside the "
                                                         "workspace")
        self.dropped(suggestion(files=[]), "it does not name 1 to 20 files it expects to change")
        self.dropped(suggestion(files=["src/a.py"] * 21), "it does not name 1 to 20 files it expects to change")
        self.dropped(suggestion(title="hidden \x1b[2J text"), "its title is not plain text the controller can show")
        self.dropped(suggestion(verification="a\u202eb"), "its verification is not plain text the controller can show")
        self.dropped(suggestion(benefit="hidden \x1b[2J text"), "its benefit is not plain text the controller can show")
        self.dropped(suggestion(request=""), "it has no request")

    def test_a_credential_in_a_suggestion_is_redacted_before_it_is_shown(self):
        secret = "sk-" + "a1" * 12
        code, output = self.suggest(self.answered(suggestion(benefit=f"Removes the token {secret} from the log.")))
        self.assertEqual(code, 0, output)
        self.assertNotIn(secret, output)
        self.assertIn("Removes the token [redacted] from the log.", output)

    def test_nothing_the_model_wrote_reaches_the_screen_or_the_record_raw(self):
        secret = "sk-" + "a1" * 12
        forged = "src/x\n\n9. Forged  [bug]\n   Start it      rm -rf"
        for what, item in (("an escape in a file name", suggestion(files=["src/\x1b[2Jevil.py"])),
                           ("lines in a file name", suggestion(files=[forged])),
                           ("a credential in a file name", suggestion(files=[f"src/{secret}.py"])),
                           ("a credential as the kind", suggestion(kind=secret)),
                           ("a credential as the evidence file", suggestion(
                               evidence=[{"file": f"src/{secret}.py", "quote": "x", "commit": ""}])),
                           ("a file name outside the folder", suggestion(files=[f"tests/{secret}\x1b.py"]))):
            with self.subTest(what):
                self.setUp()
                code, output = self.suggest(self.answered(item, suggestion(title="The one that holds")), "--path", "src")
                self.assertEqual(code, 0, output)
                saved = "".join(path.read_text() for path in self.records()[0].parent.iterdir())
                for where in (output, saved):
                    self.assertNotIn(secret, where)
                    self.assertNotIn("\x1b", where)
                self.assertNotIn("\n9. Forged", output)
                self.assertIn("1 suggestion dropped", output)
                self.assertIn("1. The one that holds", output)
                self.assertNotIn("2. ", output)

    def test_a_credential_broken_over_lines_is_not_saved_with_the_answer(self):
        secret = "sk-" + "a1" * 12
        broken = f"Removes the token {secret[:9]}\n{secret[9:]} from the log."
        code, output = self.suggest(self.answered(suggestion(benefit=broken)))
        self.assertEqual(code, 0, output)
        saved = (self.records()[0].parent / "answer.json").read_text()
        self.assertIn("Removes the token", saved)
        for where in (output, saved):
            self.assertNotIn(secret[9:], where)

    def test_a_quote_is_redacted_before_it_is_cut_for_the_screen(self):
        secret = "sk-" + "Zq9" * 9
        line = "x" * 150 + " " + secret
        (self.root / "src/calc.py").write_text((self.root / "src/calc.py").read_text() + f"# {line}\n")
        code, output = self.suggest(self.answered(suggestion(
            evidence=[{"file": "src/calc.py", "quote": f"# {line}", "commit": ""}])))
        self.assertEqual(code, 0, output)
        self.assertIn("1. Reject a text given to double", output)
        self.assertNotIn("sk-Zq9", output)

    def test_an_answer_of_another_form_than_the_schema_ends_one_suggestion_and_not_the_command(self):
        for what, item in (("a list as the kind", suggestion(kind=["bug"])), ("a text as a suggestion", "x"),
                           ("a number as the evidence", suggestion(evidence=7)),
                           ("a number as an evidence item", suggestion(evidence=[7])),
                           ("a list as the quote", suggestion(evidence=[{"file": "src/calc.py", "quote": [], "commit": ""}])),
                           ("a table as a file", suggestion(files=[{}])), ("a number as the title", suggestion(title=7))):
            with self.subTest(what):
                self.setUp()
                code, output = self.suggest(self.answered(suggestion(title="The one that holds"), item))
                self.assertEqual(code, 0, output)
                self.assertIn("1. The one that holds", output)
                self.assertIn("1 suggestion dropped", output)
                self.assertIn("suggestion 2: ", output)
                self.assertEqual((len(self.provider.calls), self.record()["suggestions"]), (1, 1))

    def test_the_line_shown_is_the_line_of_the_first_text_in_the_quote(self):
        text = (self.root / "src/calc.py").read_text()
        line = text.splitlines().index(QUOTE) + 1
        for quote in (QUOTE, "\n" + QUOTE, "\n\n" + QUOTE + "\n    return a * 2"):
            with self.subTest(quote):
                self.assertEqual(text.count(quote), 1)
                code, output = self.suggest(self.answered(suggestion(
                    evidence=[{"file": "src/calc.py", "quote": quote, "commit": ""}])))
                self.assertIn(f"Evidence      src/calc.py:{line} · {QUOTE}", output)
        path = self.root / "src/calc.py"
        path.write_text(text + "\n    \ndef triple(a):\n    return a * 3\n")
        code, output = self.suggest(self.answered(suggestion(
            evidence=[{"file": "src/calc.py", "quote": "    \ndef triple(a):", "commit": ""}])))
        self.assertIn(f"Evidence      src/calc.py:{path.read_text().splitlines().index('def triple(a):') + 1} · def triple", output)

    def test_a_quote_that_overlaps_itself_or_crosses_other_line_endings_is_not_found_once(self):
        path = self.root / "src/calc.py"
        path.write_bytes(path.read_bytes() + b"# ababab\r\n# crlf one\r\n# crlf two\r\n")
        self.dropped(suggestion(evidence=[{"file": "src/calc.py", "quote": "abab", "commit": ""}]),
                     "the quote from 'src/calc.py' is not in that file exactly once")
        self.dropped(suggestion(evidence=[{"file": "src/calc.py", "quote": "# crlf one\n# crlf two", "commit": ""}]),
                     "the quote from 'src/calc.py' is not in that file exactly once")
        code, output = self.suggest(self.answered(suggestion(
            evidence=[{"file": "src/calc.py", "quote": "# crlf one\r\n# crlf two", "commit": ""}])))
        self.assertIn("· # crlf one", output)
        self.assertNotIn("dropped", output)

    def test_a_name_git_would_take_for_something_else_is_no_commit(self):
        (self.root / "abcdef1").write_text("a file named like a hash\n")
        for name in ("HEAD", "main", "abcdef1", "-1"):
            with self.subTest(name):
                self.dropped(suggestion(evidence=[{"file": "", "quote": "", "commit": name}]),
                             f"the commit '{name}' does not exist")

    def test_at_most_three_are_shown_and_a_sixth_is_never_read(self):
        items = [suggestion(title=f"Suggestion {number}", request=f"Suggestion {number}\n\nText.") for number in range(1, 7)]
        code, output = self.suggest(self.answered(*items))
        self.assertEqual(code, 0, output)
        self.assertIn("3. Suggestion 3", output)
        self.assertNotIn("4. Suggestion 4", output)
        self.assertIn("2 more held and are not shown: at most 3 are.", output)
        self.assertIn("suggestion 6: more than 5 suggestions were returned", output)

    def test_the_request_keeps_its_lines_and_is_one_argument_of_the_command(self):
        import shlex
        request = "Reject a text\n\n\nFirst  paragraph\twith   spaces.\nSecond line.\n"
        code, output = self.suggest(self.answered(suggestion(request=request)), "--json")
        found, = json.loads(output)["suggestions"]
        self.assertEqual(found["request"], "Reject a text\n\nFirst paragraph with spaces.\nSecond line.")
        code, output = self.suggest(self.answered(suggestion(request=request)))
        typed = shlex.split(output[output.index("Start it") + len("Start it"):output.index("\n\nNothing was registered")])
        self.assertEqual(typed[1:], ["new", "improvement", found["request"]])
        self.dropped(suggestion(request="x" * 8001), "its request is over 8000 characters")

    def test_a_possible_defect_is_marked_as_not_reproduced(self):
        code, output = self.suggest(self.answered(suggestion(kind="bug")), "bug")
        self.assertIn("1. Reject a text given to double  [bug · possible defect, not reproduced]", output)
        self.assertIn("new bug 'Reject a text given to double", output)

    def test_json_holds_what_is_shown(self):
        code, output = self.suggest(self.answered(suggestion(), suggestion(kind="chore")), "--json")
        found = json.loads(output)
        self.assertEqual((code, found["calls"], found["failure"], len(found["suggestions"]), len(found["dropped"]),
                          found["uncommitted_changes"]), (0, 1, None, 1, 1, False))
        self.assertEqual(found["suggestions"][0]["known"], None)
        self.assertIn("[CODEX/refiner] starting", self.said.getvalue(), "what the call says is on standard error")
        self.assertIn("[MODEL] suggest · refiner", self.said.getvalue())


class KnownMatchTest(unittest.TestCase):
    def test_the_same_text_is_a_known_task_also_under_another_title(self):
        from verrun.core import sha
        cfg = {"tasks": {"F007": {"id": "F007", "title": "Imported under its own title",
                                  "intake_hash": sha("First line\n\nThe same text.".encode())}}}
        entries = [{"id": "F007", "status": "Completed"}]
        self.assertEqual(suggest.known_match(cfg, entries, "A title", "First line\n\nThe same text.\n"),
                         {"id": "F007", "status": "Completed"})
        self.assertIsNone(suggest.known_match(cfg, entries, "A title", "First line\n\nAnother text."))
        self.assertEqual(suggest.known_match(cfg, [], "imported, under its OWN title", "x"),
                         {"id": "F007", "status": "unknown"})


class KnownTaskTest(fast.FastFlow):
    """In a repository with a task: the suggestion that matches it says so, and the task is left as it was."""

    def suggest(self, *items):
        provider = Provider({"report": "Read.", "suggestions": list(items)})
        with patch("verrun.main.Providers", return_value=provider):
            code, output = self.cli("suggest", "--subscription-only")
        return code, output, provider

    def held(self, **changes):
        import test_verrun as legacy
        text = (self.root / legacy.PROD_PATH).read_text()
        quote = next(line for line in text.splitlines() if line.strip() and text.count(line) == 1)
        return suggestion(evidence=[{"file": legacy.PROD_PATH, "quote": quote, "commit": ""}],
                          files=[legacy.PROD_PATH], **changes)

    def test_a_suggestion_that_is_already_a_task_is_shown_with_its_id_and_status(self):
        self.registered()
        self.ok("cancel", "F001")
        code, output, provider = self.suggest(
            self.held(title="The same text", request="Keep path encoding stable"),
            self.held(title="KEEP path encoding: stable!", request="Other words\n\nBut the title of the task."),
            self.held(title="Another one", request="Keep path encoding stable\n\nIts first line is that title."),
            self.held(title="New to the project", request="Something else entirely"))
        self.assertEqual(code, 0, output)
        shown = output.split("\n\n")
        for number in (1, 2, 3):
            block = next(part for part in shown if part.startswith(f"{number}. "))
            self.assertIn("Already a task: F001, Cancelled at: Scope approval", block)
        self.assertEqual(output.count("Already a task"), 3)
        self.assertIn("1 more held and is not shown", output)
        self.assertIn("- F001 (Cancelled at: Scope approval): ", provider.calls[0]["prompt"])

    def test_a_search_leaves_an_open_task_and_its_policy_hash_as_they_were(self):
        self.registered()
        state = self.root / ".verrun/local/F001/state.json"
        before = state.read_bytes()
        policy = json.loads(before)["policy_hash"]
        code, output, provider = self.suggest(self.held())
        self.assertEqual((code, len(provider.calls)), (0, 1), output)
        self.assertEqual(state.read_bytes(), before, "the task's saved state is byte for byte what it was")
        self.assertNotIn("suggest.txt", prompt_hashes(), "the prompt of suggest is not part of a task's policy")
        self.ok("approve", "F001")
        self.assertEqual(self.state()["policy_hash"], policy, "and the task goes on under the same policy hash")
        self.assertEqual(sorted(path.name for path in (self.root / ".verrun/local/tasks").iterdir()), ["F001"])


if __name__ == "__main__":
    unittest.main()
