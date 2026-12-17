"""The answer to Draft now or write yourself, read directly from initialize.offer_documents.

No model, network or provider CLI is involved: the provider choice and the model call are replaced by stubs that
record whether the draft path was reached. The repository is an empty temporary folder.
"""
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))  # verrun, as init_support puts it

from verrun import initialize  # noqa: E402

QUESTION = "Draft now or write yourself?"


class DraftAnswer(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.found = {"root": self.root, "documents": {"README.md": "missing", "AGENTS.md": "present"},
                      "texts": {}}
        self.events = []
        self.chosen = []
        for name, value in (("prompt_for", lambda *args, **kwargs: "synthetic prompt"),
                            ("saved_draft", lambda *args, **kwargs: None),
                            ("command", lambda *args, **kwargs: "verrun"),
                            ("choose", self.choose),
                            ("draft", self.draft)):
            patcher = patch.object(initialize, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def choose(self, *args, **kwargs):
        self.chosen.append(args)
        return None, False

    def draft(self, *args, **kwargs):
        self.fail("no model call may be made in these tests")

    def offer(self, answers):
        pending = list(answers)

        def ask(question):
            self.events.append(("ask", question))
            return pending.pop(0) if pending else ""

        def out(text=""):
            self.events.append(("out", str(text)))

        return initialize.offer_documents(self.root, initialize.ENGINE, {}, self.found, ask, None, out, None)

    def questions(self):
        return [index for index, (kind, text) in enumerate(self.events) if kind == "ask" and QUESTION in text]

    def output_between(self, start, end=None):
        stop = len(self.events) if end is None else end
        return [text for kind, text in self.events[start + 1:stop] if kind == "out"]

    def names_d_and_w(self, line):
        return re.search(r"\bd\b", line) is not None and re.search(r"\bw\b", line) is not None

    def test_y_then_d_asks_again_with_hint_and_drafts(self):
        self.offer(["y", "d"])
        asked = self.questions()
        self.assertEqual(2, len(asked), "[F046 regression] y is not understood, so the question is asked once more")
        hint = [line for line in self.output_between(asked[0], asked[1]) if line.strip()]
        self.assertEqual(1, len(hint), "[F046 regression] exactly one hint line before the second question")
        self.assertTrue(self.names_d_and_w(hint[0]), "[F046 regression] the hint names d and w: " + hint[0])
        self.assertEqual(1, len(self.chosen), "[F046 regression] d as the second answer continues to drafting")

    def test_y_then_y_counts_as_write_and_says_so(self):
        result = self.offer(["y", "y"])
        asked = self.questions()
        self.assertEqual(2, len(asked), "[F046 regression] the question is asked twice, no more")
        self.assertFalse(result, "[F046 regression] a second answer not understood counts as w")
        self.assertEqual([], self.chosen, "[F046 regression] no provider is chosen and no model is called")
        self.assertEqual([], sorted(self.root.rglob("*")), "[F046 regression] nothing is written")
        after = " ".join(self.output_between(asked[-1]))
        self.assertTrue(re.search(r"\bw\b", after) or "yourself" in after.lower(),
                        "[F046 regression] init says the answer counts as w: " + repr(after))

    def test_y_then_empty_answer_writes_yourself(self):
        result = self.offer(["y", ""])
        self.assertEqual(2, len(self.questions()), "[F046 regression] y is followed by the question once more")
        self.assertFalse(result, "[F046 regression] an empty second answer means write yourself")
        self.assertEqual([], self.chosen, "[F046 regression] write yourself never reaches the draft path")

    def test_empty_answer_asks_nothing_more(self):
        result = self.offer([""])
        asked = self.questions()
        self.assertEqual(1, len(asked), "an empty answer is understood: the question is asked once")
        self.assertFalse(result, "an empty answer means write yourself")
        self.assertEqual([], [line for line in self.output_between(asked[0]) if self.names_d_and_w(line)],
                         "no hint after an understood answer")
        self.assertEqual([], self.chosen, "write yourself never reaches the draft path")

    def test_d_drafts_at_once(self):
        self.offer(["d"])
        asked = self.questions()
        self.assertEqual(1, len(asked), "d is understood: the question is asked once")
        self.assertEqual(1, len(self.chosen), "d continues to drafting")


if __name__ == "__main__":
    unittest.main()
