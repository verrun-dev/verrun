"""An idea and a suggestion are described the same way, before anything is registered or any model is called."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_suggest as fixtures
from verrun import main as app, progress, use_case, use_case_editor
from verrun.core import Blocked

REQUEST = "Confirm an order with the agreed price"
SECRETS = ("password=hunter2-correct-horse", "https://ola:hunter2@example.invalid/x", "sk-proj-hunter2" + "a1B2" * 8)
FEATURE = ["Shop staff, so that no order is charged twice", "Order ID and key in, confirmation ID out",
           "An unknown order gives 404", "", "The confirmation. Never log the key",
           "The same key gives the same ID", "Two calls at once give one row", "", "Payment"]


def answers(*lines):
    """Answers in order. One prompt too many ends as a closed terminal does."""
    given = iter(lines)

    def ask(prompt):
        try:
            return next(given)
        except StopIteration:
            raise EOFError from None
    return ask


def item(**changes):
    found = fixtures.suggestion(evidence=["src/calc.py:4 · def double(a):"], known=None, **changes)
    return found


class DescriptionTest(unittest.TestCase):
    def describe(self, start, *lines):
        self.out = []
        return use_case_editor.describe(start, answers(*lines), self.out.append)

    def test_an_idea_and_a_suggestion_give_the_same_kind_of_description(self):
        idea = use_case.from_request("improvement", item()["request"])
        found = use_case.from_suggestion(item())
        self.assertIs(type(idea), type(found))
        self.assertEqual((idea.kind, idea.request, len(idea.answers)), (found.kind, found.request, len(found.answers)))
        self.assertEqual({answer.state for answer in idea.answers}, {"open"})
        self.assertEqual([answer.state for answer in found.answers], ["suggested", "open", "suggested", "open"])

    def test_an_untouched_description_is_the_original_request(self):
        self.assertEqual(self.describe(use_case.from_request("feature", REQUEST), *[""] * 7, "y"), REQUEST)
        self.assertEqual(self.describe(use_case.from_suggestion(item()), *[""] * 4, "y"), item()["request"])

    def test_the_conditions_of_a_suggestion_are_shown_and_follow_an_edited_request(self):
        start = use_case.from_suggestion(item(first="A test of double('ab')", stop="Another module passes a text"))
        text = self.describe(start, "Callers of double", "", "", "", "y")
        self.assertIn("Conditions the suggestion gave, not confirmed by the owner\n\n"
                      "- Do first: A test of double('ab')\n- Stop if: Another module passes a text", text)
        self.assertIn("Stop if: Another module passes a text", "\n".join(self.out))
        self.assertEqual(self.describe(start, *[""] * 4, "y"), item()["request"])
        self.assertNotIn("Conditions", self.describe(use_case.from_suggestion(item()), "Callers", "", "", "", "y"))

    def test_the_answers_are_confirmed_and_the_rest_stays_open(self):
        text = self.describe(use_case.from_request("feature", REQUEST), *FEATURE, "y")
        self.assertEqual(text.splitlines()[0], REQUEST)
        confirmed, _, still_open = text.partition("### Not answered by the owner")
        self.assertIn("- Failure case: An unknown order gives 404\n", confirmed)
        self.assertIn("  - AC1. The same key gives the same ID\n  - AC2. Two calls at once give one row\n", confirmed)
        self.assertIn("- Must stay the same", still_open)
        self.assertNotIn("Must stay the same", confirmed)
        self.assertNotIn("Suggested by a model", text)

    def test_a_suggestion_can_be_accepted_replaced_removed_or_left_unconfirmed(self):
        start, benefit, check = use_case.from_suggestion(item()), item()["benefit"], item()["verification"]
        for replies, state, value in ((["y"], "confirmed", benefit), (["Callers see the mistake"], "confirmed",
                                                                      "Callers see the mistake"),
                                      (["-"], "open", None), ([""], "suggested", benefit)):
            with self.subTest(replies=replies):
                text = self.describe(start, *replies, "Numbers", "", "", "y")
                case = {"confirmed": "### Confirmed by the owner", "suggested": "### Suggested by a model",
                        "open": "### Not answered"}
                section = text[text.index(case[state]):].split("\n### ", 1)[0]
                self.assertIn("- User and purpose" + (f": {value}" if value else "\n"), section + "\n")
                self.assertIn(f"  - AC1. {check}", text[text.index("### Suggested by a model"):])
                self.assertIn("### Found in the source", text)
                self.assertIn("### Files the suggestion expected to change, not approved", text)
                if value != benefit:
                    self.assertNotIn(benefit, text)

    def test_an_answer_can_be_changed_and_the_difference_is_shown(self):
        text = self.describe(use_case.from_request("bug", REQUEST), "", "Send it twice", "One row", "", "", "", "",
                             "3", "Send the same key twice", "1", "Reject a repeated order", "y")
        shown = "\n".join(self.out)
        self.assertIn("Changed: How to reproduce\n  - Send it twice (confirmed)\n  + Send the same key twice (confirmed)",
                      shown)
        self.assertIn(f"Changed: Request\n  - {REQUEST}\n  + Reject a repeated order", shown)
        self.assertTrue(text.startswith("Reject a repeated order\n"))
        self.assertNotIn("Send it twice", text)

    def test_a_secret_is_refused_without_being_repeated(self):
        start = use_case.from_request("docs", REQUEST)
        text = self.describe(start, *SECRETS[:2], "The token is in the keychain", "", "", "", "y")
        shown = "\n".join(self.out)
        self.assertNotIn("hunter2", text + shown)
        self.assertIn("It was not kept", shown)
        self.assertIn("- User and purpose: The token is in the keychain", text)
        for secret in SECRETS:
            self.assertEqual(use_case.typed_problem(secret), use_case.SECRET_REFUSED)
        self.assertIsNone(use_case.typed_problem("The token must be numeric and the password: at least 12 characters"))
        self.assertIsNotNone(use_case.problem("\x1b[2J clear"))
        self.assertIsNotNone(use_case.problem("x" * (use_case.MAX_BYTES + 1)))

    def test_cancel_and_repeated_unusable_answers_give_nothing(self):
        start = use_case.from_request("docs", REQUEST)
        self.assertIsNone(self.describe(start, "", "", "", "", "q"))
        self.assertIsNone(self.describe(start, "", "", "", "", "", "9", "0"))
        with self.assertRaises(EOFError):
            self.describe(start, "", "")

    def test_the_full_text_can_be_read_before_it_is_used(self):
        text = self.describe(use_case.from_request("docs", REQUEST), "New users", "", "", "", "t", "y")
        self.assertIn(text, "\n".join(self.out))


class CommandTest(fixtures.Suggest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {key: "" for key in progress.CI_VARIABLES}))
        self.tasks = self.root / ".verrun/local/tasks"

    def new(self, *argv, lines=(), terminal=True):
        out = StringIO()
        with patch.object(app, "at_terminal", return_value=terminal), patch("builtins.input", answers(*lines)), \
                patch.object(app, "start", return_value=0) as self.start, redirect_stdout(out), redirect_stderr(out):
            code = app.main(["new", *argv], self.root)
        return code, out.getvalue()

    def written(self):
        """Every project file with its content, and Git's own view. Not the files inside .git: Git's background
        maintenance after the fixture's commit adds and removes its lock there at any time."""
        files = {path.relative_to(self.root).as_posix(): path.read_bytes() if path.is_file() else None
                 for path in self.root.rglob("*") if ".git" not in path.relative_to(self.root).parts}
        return files, self.git("status", "--porcelain", "--ignored"), self.git("for-each-ref")

    def spec(self):
        return (self.tasks / "F001/SPEC.md").read_text()

    def test_new_registers_the_description_and_starts_as_before(self):
        code, output = self.new("--describe", "--subscription-only", REQUEST, lines=[*FEATURE, "y"])
        self.assertEqual(code, 0, output)
        self.assertIn("AC2. Two calls at once give one row", self.spec())
        self.assertEqual(json.loads((self.tasks / "F001/intake.json").read_text())["title"], REQUEST)
        self.start.assert_called_once()

    def test_without_describe_nothing_is_asked(self):
        code, output = self.new("--subscription-only", REQUEST)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.spec(), f"# F001 · {REQUEST}\n\n## Request\n\n{REQUEST}\n")

    def test_cancel_or_a_closed_terminal_registers_and_writes_nothing(self):
        before = self.written()
        for lines, expected in (([*FEATURE, "q"], 0), (FEATURE[:3], 130)):
            with self.subTest(expected=expected):
                code, output = self.new("--describe", "--subscription-only", REQUEST, lines=lines)
                self.assertEqual(code, expected, output)
                self.start.assert_not_called()
                self.assertEqual(self.written(), before)

    def test_what_would_refuse_the_task_is_said_before_the_first_question(self):
        with self.assertRaisesRegex(Blocked, "needs an interactive terminal.* intake FILE"):
            self.new("--describe", REQUEST, terminal=False)
        with self.assertRaisesRegex(Blocked, "needs an interactive terminal"):
            self.new("--describe", "--non-interactive", REQUEST)
        with self.assertRaises(Blocked) as refused:
            self.new("--describe", f"Use {SECRETS[2]}")
        self.assertNotIn("hunter2", str(refused.exception))
        code, output = self.new("--describe", "--auto", REQUEST)
        self.assertEqual(code, app.STOPPED, output)
        self.assertFalse(self.tasks.exists())
        self.new("--subscription-only", REQUEST)
        with self.assertRaisesRegex(Blocked, "F001 already has this first line"):
            self.new("--describe", REQUEST)

    def choose(self, *lines, **changes):
        provider = fixtures.Provider(self.answered(fixtures.suggestion(**changes)))
        provider.subscription = provider.claude = True
        with patch.object(app, "at_terminal", return_value=True), patch("builtins.input", answers(*lines)), \
                patch.object(app, "start", return_value=0) as self.start:
            code, output = self.suggest(provider)
        self.assertEqual(len(provider.calls), 1)
        return code, output

    def test_a_suggestion_is_described_with_d_and_its_number(self):
        code, output = self.choose("d1", "y", "Numbers work as before", "", "", "y", "n")
        self.assertEqual(code, 0, output)
        self.assertIn("### Confirmed by the owner\n\n- User and purpose: A caller that passes a text", self.spec())
        self.assertIn("- Must stay the same: Numbers work as before", self.spec())
        self.assertIn("### Suggested by a model, not confirmed by the owner\n\n- Acceptance criteria:", self.spec())
        self.assertIn("src/calc.py:", self.spec())
        self.start.assert_called_once()

    def test_an_accepted_suggestion_keeps_its_exact_request(self):
        code, output = self.choose("D1", "", "", "", "", "y", "n")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.spec().endswith("## Request\n\n" + fixtures.suggestion()["request"] + "\n"))

    def test_a_cancelled_suggestion_registers_nothing(self):
        code, output = self.choose("d1", "", "", "", "", "q")
        self.assertEqual(code, 0, output)
        self.assertIn("Nothing was registered or started.", output)
        self.assertFalse(self.tasks.exists())


class RefinementTest(fixtures.Suggest):
    def test_the_refiner_reads_the_states_the_owner_saw(self):
        self.enterContext(patch.dict(os.environ, {key: "" for key in progress.CI_VARIABLES}))
        provider, out = fixtures.Provider({}), StringIO()
        provider.subscription = provider.claude = True
        with patch.object(app, "at_terminal", return_value=True), patch("builtins.input", answers(*FEATURE, "y")), \
                patch.object(app, "start", return_value=0), redirect_stdout(out), redirect_stderr(out):
            app.main(["new", "--describe", "--subscription-only", REQUEST], self.root)
        with patch("verrun.main.Providers", return_value=provider), redirect_stdout(out), redirect_stderr(out):
            try:
                app.main(["refine", "F001", "--subscription-only", "--no-check"], self.root)
            except Exception as error:  # the empty answer is refused; only the prompt matters here
                out.write(repr(error))
        self.assertTrue(provider.calls, out.getvalue())
        prompt = provider.calls[0]["prompt"]
        self.assertIn("### Confirmed by the owner", prompt)
        self.assertIn("  - AC1. The same key gives the same ID", prompt)
        self.assertLess(prompt.index("### Not answered by the owner"), prompt.index("- Must stay the same"))


if __name__ == "__main__":
    unittest.main()
