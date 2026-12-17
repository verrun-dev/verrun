"""F056: the typed command of an automatic run is shown shortened in the commit message and in the report.

The stored actor keeps the full command. The real CLI runs with the fake agents and fake build checks of
tests/test_auto_run.py. No model, provider CLI or network is used, and every text here is synthetic.
"""
from pathlib import Path
import re
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_auto_run as auto_run
from verrun import views

ELLIPSIS = "…"
MARKER = "Quillwortmarker"
FIRST = "Keep the owner's path encoding stable when a synthetic request path has many segments"
REQUEST = (FIRST + "\n\n"
           f"The second paragraph names {MARKER} in a synthetic example of a request path.\n\n"
           "The third paragraph closes the synthetic request.")
CUT = FIRST[:59] + ELLIPSIS
LONG = shlex.join(["./verrun", "new", "bug", REQUEST, "--auto"])
SHORT = shlex.join(["./verrun", "new", "bug", CUT, "--auto"])
SENTENCE = re.compile(r"Final approval by an automatic run \((.+?)\): ")


class ShortApproval(auto_run.AutoRun):
    def long_run(self):
        code, output = self.auto("new", "bug", REQUEST, "--auto")
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertTrue(self.committed(), output)

    def message(self):
        self.assertTrue(self.committed(), "the task was committed")
        return self.git("log", "-1", "--format=%B", "verrun/F001")

    def approvals(self):
        flow = self.flow()
        text = views.report_markdown(flow, views.status(flow))
        self.assertIn("## Approvals", text)
        section = text.split("## Approvals", 1)[1].split("## History", 1)[0]
        return section, [line for line in section.splitlines() if line.startswith("- ")]


class CommitMessageTest(ShortApproval):
    def test_the_commit_sentence_holds_the_shortened_command(self):
        self.long_run()
        joined = " ".join(self.message().split())
        self.assertIn(f"Final approval by an automatic run ({SHORT}): ", joined,
                      "[F056 regression] the commit message shows the shortened command")

    def test_the_shortened_argument_has_one_line_and_no_second_paragraph(self):
        self.long_run()
        message = self.message()
        joined = " ".join(message.split())
        found = SENTENCE.search(joined)
        self.assertIsNotNone(found, "[F056 regression] the commit message has the automatic approval sentence")
        words = shlex.split(found.group(1))
        self.assertEqual(words, ["./verrun", "new", "bug", CUT, "--auto"],
                         "[F056 regression] the request is cut to the first 59 characters of its first line")
        self.assertNotIn("\n", words[3], "[F056 regression] the shortened argument has no line break")
        self.assertIn(shlex.quote(CUT), joined, "[F056 regression] the cut argument is in the commit message")
        self.assertNotIn(MARKER, joined, "[F056 regression] no text of the second paragraph in the commit message")


class ReportTest(ShortApproval):
    def test_the_report_shows_the_shortened_command_for_each_approval(self):
        self.long_run()
        section, lines = self.approvals()
        self.assertEqual(len(lines), len(self.actors()), "one Approvals line for each stored approval")
        for line in lines:
            self.assertTrue(line.endswith(f"· automatic · {SHORT}"),
                            f"[F056 regression] report approvals show the shortened command: {line!r}")
        self.assertNotIn(LONG, section, "[F056 regression] the Approvals section does not repeat the full command")
        self.assertNotIn(MARKER, section, "[F056 regression] no text of the second paragraph under Approvals")


class StaysTest(ShortApproval):
    # These guard behaviour that stays, and pass before and after the change.
    def test_the_state_still_holds_the_full_command(self):
        self.long_run()
        actors = self.actors()
        self.assertIn("final", actors)
        self.assertEqual(set(actors.values()), {f"automatic · {LONG}"}, "the stored actor keeps the full command")

    def test_a_short_command_is_shown_unchanged(self):
        code, output = self.auto(*auto_run.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        joined = " ".join(self.message().split())
        self.assertIn(f"Final approval by an automatic run ({auto_run.TYPED}): ", joined)
        _, lines = self.approvals()
        self.assertEqual(len(lines), len(self.actors()))
        for line in lines:
            self.assertTrue(line.endswith(f"· automatic · {auto_run.TYPED}"), line)

    def test_an_owner_approval_reads_as_today(self):
        # The owner at the terminal answers every approval of a deep-risk task, as in test_auto_run.py.
        self.terminal, self.answer = True, "commit"
        self.providers.detail.update(risk="deep", pipeline="standard")
        code, output = self.auto(*auto_run.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        self.assertEqual(set(self.actors().values()), {auto_run.OWNER})
        message = self.message()
        self.assertIn("Final approval by the owner: ", " ".join(message.split()))
        self.assertNotIn("automatic run", message)
        _, lines = self.approvals()
        self.assertEqual(len(lines), len(self.actors()))
        for line in lines:
            self.assertTrue(line.endswith("· terminal owner"), line)


if __name__ == "__main__":
    unittest.main()
