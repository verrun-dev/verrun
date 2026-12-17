"""The checks a person accepted in .verrun/verrun.toml reach the prompt that drafts README.md and AGENTS.md.

No model, network or provider CLI is involved: the repository is a synthetic Python project in a temporary
folder, the provider choice is a stub and the model call fails the test if it is ever reached.
"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from init_support import python_repository  # noqa: E402  (puts src on sys.path)

from verrun import initialize, prompts  # noqa: E402

WANTED = ["README.md", "AGENTS.md"]
COMMAND = "python -m unittest discover -s tests"
STATEMENT = "accepted by a person as the checks of this project (configured, not run)"
NOT_UNVERIFIED = "do not mark them as not yet verified"
NO_PASS_CLAIM = "do not claim that the build or the tests pass"
MARKER = "synthetic-local-marker-f048"
TODAY = "marked as not yet verified.\n\nDocuments to write: README.md and AGENTS.md\n"

SHARED_WITH_CHECKS = "\n".join([
    "schema_version = 2",
    'project = "calc"',
    "",
    "[quality]",
    'diff = ["git", "diff", "--check"]',
    "",
    "[[quality.checks]]",
    'name = "UNITTEST"',
    'argv = ["python", "-m", "unittest", "discover", "-s", "tests"]',
]) + "\n"

SHARED_WITHOUT_CHECKS = "\n".join([
    "schema_version = 2",
    'project = "calc"',
    "",
    "[quality]",
    'diff = ["git", "diff", "--check"]',
]) + "\n"

LOCAL_WITH_MARKER = "\n".join([
    "[[quality.checks]]",
    'name = "LOCAL"',
    f'argv = ["{MARKER}"]',
]) + "\n"


class DraftChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = python_repository(Path(folder.name) / "calc")
        self.events = []

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def prompt(self):
        return initialize.prompt_for(initialize.ENGINE, initialize.discover(self.root), WANTED)

    def expected_today(self, found):
        return prompts.fill("init/documents", documents=" and ".join(WANTED), existing="",
                            evidence=initialize.evidence(found), checks="")

    def offer(self):
        """offer_documents up to the question Run this model call?, answered no: no model is ever called."""
        for name, value in (("saved_draft", lambda *args, **kwargs: None),
                            ("command", lambda *args, **kwargs: "verrun"),
                            ("choose", lambda *args, **kwargs: ({"provider": "codex", "model": "fake-large"}, False)),
                            ("draft", self.no_draft)):
            patcher = patch.object(initialize, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        pending = ["d", "n"]

        def ask(question):
            self.events.append(("ask", question))
            return pending.pop(0) if pending else ""

        def out(text=""):
            self.events.append(("out", str(text)))

        found = initialize.discover(self.root)
        result = initialize.offer_documents(self.root, initialize.ENGINE, {}, found, ask, None, out, None)
        self.assertFalse(result, "[F048 regression] no to Run this model call? writes nothing")
        return "\n".join(text for kind, text in self.events if kind == "out")

    def no_draft(self, *args, **kwargs):
        self.fail("[F048 regression] no model call may be made in these tests")

    def evidence_line(self, printed):
        lines = [line for line in printed.splitlines() if "Evidence sent:" in line]
        self.assertEqual(1, len(lines), "[F048 regression] one Evidence sent line is shown: " + repr(printed))
        return lines[0]

    def test_prompt_holds_accepted_command_and_statement(self):
        self.write(initialize.SHARED, SHARED_WITH_CHECKS)
        prompt = self.prompt()
        self.assertIn(COMMAND, prompt, "[F048 regression] the accepted test command is in the prompt")
        self.assertIn(STATEMENT, prompt, "[F048 regression] the prompt says a person accepted the checks")
        self.assertIn(NOT_UNVERIFIED, prompt,
                      "[F048 regression] the prompt asks not to call the accepted commands unverified")
        self.assertIn(NO_PASS_CLAIM, prompt, "[F048 regression] the prompt forbids claiming that the tests pass")

    def test_local_settings_never_in_prompt(self):
        self.write(initialize.SHARED, SHARED_WITH_CHECKS)
        self.write(".verrun/verrun.local.toml", LOCAL_WITH_MARKER)
        prompt = self.prompt()
        self.assertIn(COMMAND, prompt, "[F048 regression] the shared check is read while the local file exists")
        self.assertNotIn(MARKER, prompt, "[F048 regression] nothing from verrun.local.toml is in the prompt")
        self.assertNotIn("LOCAL:", prompt, "[F048 regression] the local check name is not in the prompt")
        printed = self.offer()
        self.assertNotIn(MARKER, printed, "[F048 regression] nothing from verrun.local.toml is shown as sent")

    def test_a_command_that_looks_like_it_holds_a_credential_is_left_out(self):
        token = "ghp_" + "a" * 36
        self.write(".verrun/verrun.toml", SHARED_WITH_CHECKS + "\n".join([
            "", "[[quality.checks]]", 'name = "PRIVATE"', f'argv = ["mvn", "verify", "-Dtoken={token}"]', ""]))
        prompt = self.prompt()
        self.assertNotIn(token, prompt)
        self.assertNotIn("PRIVATE", prompt)
        self.assertIn("python -m unittest discover -s tests", prompt, "the other check is still sent")

    def test_without_verrun_toml_prompt_is_unchanged(self):
        self.assertFalse((self.root / initialize.SHARED).exists(), "[F048 regression] no shared file here")
        found = initialize.discover(self.root)
        prompt = initialize.prompt_for(initialize.ENGINE, found, WANTED)
        self.assertEqual(self.expected_today(found), prompt,
                         "[F048 regression] without verrun.toml the prompt is the one of today")
        self.assertIn(TODAY, prompt, "[F048 regression] the wording of today is kept byte for byte")
        self.assertNotIn("accepted by a person", prompt, "[F048 regression] no acceptance statement without checks")
        self.assertNotIn("verrun.toml", prompt, "[F048 regression] no verrun.toml section without the file")

    def test_context_only_prompt_equals_prompt_without_file(self):
        without = self.prompt()
        self.write(initialize.SHARED, initialize.shared_text(self.root))
        found = initialize.discover(self.root)
        context_only = initialize.prompt_for(initialize.ENGINE, found, WANTED)
        self.assertEqual(without, context_only,
                         "[F048 regression] context-only settings leave the prompt as it is without the file")
        self.assertEqual(self.expected_today(found), context_only,
                         "[F048 regression] context-only settings give the prompt of today")

    def test_evidence_sent_line_names_verrun_toml(self):
        self.write(initialize.SHARED, SHARED_WITH_CHECKS)
        line = self.evidence_line(self.offer())
        self.assertIn(".verrun/verrun.toml", line, "[F048 regression] the Evidence sent line names verrun.toml: " + line)
        names = line.split("Evidence sent: ", 1)[1].rsplit(" (", 1)[0]
        self.assertTrue(names.endswith(".verrun/verrun.toml"),
                        "[F048 regression] verrun.toml is appended after the existing names: " + line)
        for earlier in ("pyproject.toml", "tests/test_calc.py", "src/calc/__init__.py"):
            self.assertIn(earlier, names, "[F048 regression] the existing names stay in the line: " + line)
            self.assertLess(names.index(earlier), names.index(".verrun/verrun.toml"),
                            "[F048 regression] the existing names keep their place before verrun.toml: " + line)

    def test_evidence_sent_without_checks_omits_verrun_toml(self):
        for text in (initialize.shared_text(self.root), SHARED_WITHOUT_CHECKS):
            with self.subTest(text=text.splitlines()[-1]):
                self.events = []
                self.write(initialize.SHARED, text)
                line = self.evidence_line(self.offer())
                self.assertNotIn("verrun.toml", line,
                                 "[F048 regression] no checks, so verrun.toml is not named as sent: " + line)
                self.assertIn("pyproject.toml", line, "[F048 regression] the existing names are still shown: " + line)


if __name__ == "__main__":
    unittest.main()
