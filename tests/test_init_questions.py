"""What init asks the owner before it drafts README.md and AGENTS.md in a repository with no source code.

The repository cannot say what the project is for, so init asks: at most five questions, each skipped with Enter,
after a model is chosen and before the one model call. No model, network or provider CLI is involved here: the
choice of model and the call are stubs, and the call records the prompt it would have sent.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))  # verrun, as init_support puts it

from verrun import initialize  # noqa: E402

DRAFT_QUESTION = "Draft now or write yourself?"
PURPOSE = "What should this project solve"
USE = "How will it be used"
TECHNOLOGY = "Which language, framework and build tool"
SERVICES = "Which database or external services"
RULES = "What must a coding agent always do"
ALL = [PURPOSE, USE, TECHNOLOGY, SERVICES, RULES]
ANSWERS = {PURPOSE: "Track refunds for a small web shop, for the two people in support.",
           USE: "An HTTP API behind the shop's admin pages.",
           TECHNOLOGY: "Kotlin, Spring Boot and Maven.",
           SERVICES: "PostgreSQL, and the payment provider's refund API.",
           RULES: "Never change a migration that has been released."}
HEADING = "===== Answers from the owner ====="
MODEL = {"provider": "codex", "model": "synthetic-model"}


class Screen:
    def markdown(self, text):
        pass


class Questions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "refunds"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.asked, self.printed, self.prompts = [], [], []
        for name, value in (("choose", lambda *args, **kwargs: (dict(MODEL), False)), ("draft", self.draft)):
            patcher = patch.object(initialize, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def draft(self, root, cfg, model, prompt, wanted):
        self.prompts.append(prompt)
        return {name: f"# {name}\n\nSynthetic draft.\n" for name in wanted}

    def offer(self, answers, save="n"):
        """Run the offer of documents. answers: text a question contains -> the answer. The draft is chosen, the
        call is confirmed, and the drafts are saved or not as `save` says."""
        rules = {DRAFT_QUESTION: "d", "Run this model call?": "y", "Save ": save, "Show it again": "n", **answers}

        def ask(question):
            self.asked.append(question)
            return next((answer for text, answer in rules.items() if text in question), "")

        found = initialize.discover(self.root)
        wanted = initialize.wanted_documents(found)
        self.base = initialize.prompt_for(initialize.ENGINE, found, wanted, [])
        return initialize.offer_documents(self.root, initialize.ENGINE, {}, found, ask,
                                          None, lambda text="": self.printed.append(str(text)), Screen())

    def own_questions(self):
        return [next(text for text in ALL if text in question) for question in self.asked
                if any(text in question for text in ALL)]

    def output(self):
        return "\n".join(self.printed)

    def test_an_empty_repository_gets_five_questions_between_the_model_choice_and_the_call(self):
        self.offer(ANSWERS)
        self.assertEqual(ALL, self.own_questions(), "the five questions, in this order")
        order = [index for index, question in enumerate(self.asked)
                 if DRAFT_QUESTION in question or PURPOSE in question or "Run this model call?" in question]
        self.assertEqual(sorted(order), order)
        self.assertEqual(3, len(order), "asked after the draft was chosen and before the call is confirmed")
        self.assertEqual(1, len(self.prompts), "one model call")
        prompt = self.prompts[0]
        self.assertIn(HEADING, prompt)
        for text, answer in ANSWERS.items():
            self.assertIn(answer, prompt, "the answer reaches the prompt: " + text)
        self.assertIn("not found in it", prompt, "the prompt says the answers are the owner's, not the repository's")
        self.assertIn("your 5 answers", self.output(), "the owner is told that the answers are sent")

    def test_enter_at_every_question_sends_the_prompt_as_it_was_before(self):
        self.offer({})
        self.assertEqual(ALL, self.own_questions())
        self.assertEqual([self.base], self.prompts, "no answer: the prompt is byte for byte the one without questions")
        self.assertNotIn("answer", self.output().split("One model call drafts")[1])

    def test_only_the_answers_given_are_sent(self):
        self.offer({PURPOSE: ANSWERS[PURPOSE], SERVICES: ANSWERS[SERVICES]})
        prompt = self.prompts[0]
        self.assertIn(ANSWERS[PURPOSE], prompt)
        self.assertIn(ANSWERS[SERVICES], prompt)
        self.assertNotIn(TECHNOLOGY, prompt, "a skipped question is not in the prompt either")
        self.assertIn("your 2 answers", self.output())

    def test_a_repository_with_source_code_is_asked_nothing_new(self):
        self.write("src/calc/__init__.py", "def add(a, b):\n    return a + b\n")
        self.offer(ANSWERS)
        self.assertEqual([], self.own_questions(), "the files say what the project is: no question")
        self.assertEqual([self.base], self.prompts)

    def test_a_repository_with_only_a_test_file_is_asked_nothing_new(self):
        self.write("tests/test_calc.py", "import unittest\n")
        self.offer(ANSWERS)
        self.assertEqual([], self.own_questions())

    def test_a_build_file_answers_the_question_about_technology(self):
        self.write("pyproject.toml", '[project]\nname = "refunds"\nversion = "0.1.0"\n')
        self.offer(ANSWERS)
        self.assertEqual([PURPOSE, USE, SERVICES, RULES], self.own_questions())

    def test_a_document_that_is_not_drafted_gets_no_question(self):
        self.write("AGENTS.md", "# Rules\n\nRun the tests before you finish.\n")
        self.offer(ANSWERS)
        self.assertEqual([PURPOSE, USE, TECHNOLOGY, SERVICES], self.own_questions(),
                         "AGENTS.md is kept, so the rules for agents are not asked for")
        self.asked.clear()
        (self.root / "AGENTS.md").unlink()
        self.write("README.md", "# Refunds\n\nTracks refunds for the shop.\n")
        self.offer(ANSWERS)
        self.assertEqual([TECHNOLOGY, SERVICES, RULES], self.own_questions(),
                         "README.md is kept, so what the project is for is not asked for")

    def test_an_answer_that_looks_like_a_credential_is_left_out_and_said_so(self):
        token = "ghp_" + "a" * 36
        self.offer({**ANSWERS, SERVICES: f"PostgreSQL with token {token}"})
        prompt = self.prompts[0]
        self.assertNotIn(token, prompt)
        self.assertNotIn(SERVICES, prompt, "the whole answer is left out, not a part of it")
        self.assertIn(ANSWERS[PURPOSE], prompt, "the other answers are still sent")
        self.assertIn("credential", self.output())
        self.assertNotIn(token, self.output())
        self.assertIn("your 4 answers", self.output())

    def test_an_answer_is_one_printable_line_of_limited_length(self):
        self.offer({PURPOSE: "  Refunds\x1b[31m for\tthe   shop\x00 " + "x" * 2000})
        line = next(line for line in self.prompts[0].splitlines() if line.startswith("  Refunds"))
        self.assertNotIn("\x1b", line)
        self.assertNotIn("\x00", line)
        self.assertTrue(line.startswith("  Refunds [31m for the shop x"), line[:60])
        self.assertEqual(initialize.ANSWER_LIMIT, len(line.strip()))

    def test_the_answers_are_saved_nowhere_and_the_unsaved_draft_is_found_again(self):
        self.offer(ANSWERS, save="n")
        saved = self.root / initialize.DRAFT
        text = saved.read_text()
        for answer in ANSWERS.values():
            self.assertNotIn(answer, text, "the draft file holds the drafts, not the answers")
        self.assertEqual(sorted(["created", "documents", "model", "prompt_sha256", "provider"]),
                         sorted(json.loads(text)))
        others = [path for path in self.root.rglob("*") if path.is_file() and ".git/" not in path.as_posix() + "/"
                  and path != saved]
        for path in others:
            self.assertNotIn(ANSWERS[PURPOSE], path.read_text(errors="replace"), str(path))
        self.asked.clear()
        self.printed.clear()
        self.offer({"Show it again": "y"}, save="n")
        self.assertTrue([question for question in self.asked if "Show it again" in question],
                        "init offers the earlier draft again while the repository is unchanged")
        self.assertEqual(1, len(self.prompts), "showing it again calls no model")
        self.assertEqual([], self.own_questions(), "and asks none of the questions again")

    def test_without_a_chosen_model_no_question_is_asked(self):
        with patch.object(initialize, "choose", lambda *args, **kwargs: (None, False)):
            result = self.offer(ANSWERS)
        self.assertFalse(result)
        self.assertEqual([], self.own_questions(), "nobody is asked for answers that no call would use")
        self.assertEqual([], self.prompts)


if __name__ == "__main__":
    unittest.main()
