"""F016: a review that does not approve shows its report in the terminal, directly below the line that announced it.

The workflow runs with the fake providers of test_verrun and the final-review setup of test_learning_candidates
(test_intake's fake stages and gates): no model, network or CLI is used. Credential-shaped values are built from parts.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_intake
import test_verrun
from verrun import progress
from verrun.core import Blocked, sha
from verrun.providers import redact

MARK = "[F016 regression]"
LIMIT_LINES, LIMIT_CHARS = 40, 6000
REVIEW_STAGES = {"review", "rereview", "final-review"}
SENTINEL = "Sentinel NOT-FOR-SCREEN one.\n\nSentinel NOT-FOR-SCREEN two.\n"


def indented(lines):
    return ["  " + line if line else "" for line in lines]


def normalized(output, root):
    """Output with the scratch root, the run directory suffixes and all numbers masked."""
    text = re.sub(r"-[a-z0-9_]{8}(?=/|$)", "-<run>", output.replace(str(root), "<root>"), flags=re.M)
    return re.sub(r"\d+", "<n>", text)


def unsafe_report():
    """Escape sequences, a carriage return, a tab, a C1 character, DEL and two values redact masks."""
    return ("Colour " + "\x1b[31m" + "red" + "\x1b[0m" + " text\n"
            + "car" + "\r" + "riage\n"
            + "a" + "\t" + "b\n"
            + "c1 " + "\x9b" + "2J\n"
            + "del" + "\x7f" + "ete\n"
            + "key " + test_verrun.FAKE_KEY + "\n"
            + "auth Bearer" + "\t" + "q" * 12 + "Z" * 12 + "\n")


UNSAFE_SHOWN = ["  Colour ?[31mred?[0m text", "  car?riage", "  a    b", "  c1 ?2J", "  del?ete",
                "  key [redacted]", "  auth Bearer    [redacted]"]


class ScriptedProviders(test_verrun.FakeProviders):
    """The fake providers of test_verrun; a scripted (stage, role) answers with its next verdict and report."""

    def __init__(self):
        super().__init__()
        self.script = {}
        self.plans = []
        self.risk = "normal"

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        stage = result.data["stage"]
        if stage == "refine":
            result.data["refinement"]["risk"] = self.risk
        elif stage == "consolidate" and self.plans:
            result.data["report"] = self.plans.pop(0)
        answers = self.script.get((stage, role))
        if answers:
            result.data["verdict"], result.data["report"] = answers.pop(0)
        return result


class ReviewFindingsFixture(unittest.TestCase):
    flow = test_verrun.WorkflowTest.flow
    git = test_verrun.WorkflowTest.git
    load = test_verrun.WorkflowTest.load
    confirm = test_verrun.WorkflowTest.confirm

    def setUp(self):
        test_verrun.WorkflowTest.setUp(self)
        self.providers = ScriptedProviders()
        self.said = []
        self.on_say = None
        self.plan_output = ""

    def run_step(self, step):
        """Everything one step prints, and the Blocked it stopped with or None. Each progress.say is recorded."""
        output, original = StringIO(), progress.say

        def say(text):
            self.said.append(text)
            if self.on_say:
                self.on_say(text)
            original(text)

        with redirect_stdout(output), patch.object(progress, "say", say):
            try:
                step()
            except Blocked as error:
                return output.getvalue(), error
        return output.getvalue(), None

    def plan_review(self):
        with redirect_stdout(StringIO()):
            self.flow.refine()
            self.flow.approve("baseline", self.confirm)
        return self.run_step(self.flow.advance)

    def final_review(self):
        with redirect_stdout(StringIO()) as quiet:
            self.flow.refine()
            self.flow.approve("baseline", self.confirm)
            self.flow.advance()
        self.plan_output = quiet.getvalue()
        self.assertEqual(self.flow.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the fixture reaches plan approval")
        with redirect_stdout(StringIO()):
            self.flow.approve("plan", self.confirm)
        return self.run_step(self.flow.advance)

    def below(self, output, header, nth=0):
        """The nth line that starts with header, the lines directly below it that are indented or empty, and its index."""
        lines = output.splitlines()
        found = [index for index, line in enumerate(lines) if line.startswith(header)]
        self.assertGreater(len(found), nth, f"{MARK} no line {nth + 1} starting with {header!r} in:\n{output}")
        start = found[nth]
        block = []
        for line in lines[start + 1:]:
            if line and not line.startswith("  "):
                break
            block.append(line)
        return lines[start], block, start

    def findings_said(self):
        return [text for text in self.said if text.startswith("  ")]

    def blocked_tester(self, report):
        self.providers.script = {("review", "tester"): [("BLOCKED", report)]}
        output, error = self.plan_review()
        self.assertIsInstance(error, Blocked, f"{MARK} a BLOCKED plan review stops the task")
        header, block, _ = self.below(output, "[TESTER] BLOCKED")
        return output, header, block


class PlanReviewFindingsTest(ReviewFindingsFixture):
    def test_a_rejected_tester_review_shows_its_report_below_its_own_line_only(self):
        self.providers.script = {
            ("review", "tester"): [("CHANGES_REQUIRED",
                                    "\n  \n## Findings\n\n- The plan misses the stale report case.\n\n")],
            ("review", "architect"): [("APPROVED", "Architect note ARCHITECT-ONLY-TEXT.\n")]}
        output, error = self.plan_review()
        self.assertIsNone(error, f"{MARK} a rejected plan review is revised, not stopped")
        _, block, _ = self.below(output, "[TESTER] CHANGES_REQUIRED")
        self.assertEqual(block, ["  ## Findings", "", "  - The plan misses the stale report case."],
                         f"{MARK} the tester's report, two-space indented, directly below its verdict line")
        self.assertNotIn("ARCHITECT-ONLY-TEXT", output, f"{MARK} an approved report is not printed")
        _, block, _ = self.below(output, "[ARCHITECT] APPROVED")
        self.assertEqual(block, [], f"{MARK} nothing new below an approved verdict line")
        self.assertEqual(len(self.findings_said()), 1, f"{MARK} one progress.say call per non-approved review")
        self.assertEqual(self.flow.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the run goes on as before")

    def test_both_reviewers_rejecting_each_show_their_own_report(self):
        self.providers.script = {
            ("review", "tester"): [("CHANGES_REQUIRED", "Tester finding one.\nTester finding two.\n")],
            ("review", "architect"): [("CHANGES_REQUIRED", "Architect finding.\n")]}
        output, error = self.plan_review()
        self.assertIsNone(error, f"{MARK} rejected plan reviews are revised, not stopped")
        _, tester, _ = self.below(output, "[TESTER] CHANGES_REQUIRED")
        _, architect, _ = self.below(output, "[ARCHITECT] CHANGES_REQUIRED")
        self.assertEqual(tester, ["  Tester finding one.", "  Tester finding two."], f"{MARK} tester report below its line")
        self.assertEqual(architect, ["  Architect finding."], f"{MARK} architect report below its line")
        said = self.findings_said()
        self.assertEqual(len(said), 2, f"{MARK} exactly one progress.say call per non-approved review")
        self.assertEqual(sorted(said), sorted(["\n".join(tester), "\n".join(architect)]),
                         f"{MARK} each call holds that review's whole block")

    def test_a_rejected_rereview_shows_its_own_report(self):
        self.providers.plans = ["# Plan\n\nRevision one.\n", "# Plan\n\nRevision two.\n"]
        self.providers.script = {
            ("review", "tester"): [("CHANGES_REQUIRED", "First round finding.\n")],
            ("rereview", "tester"): [("CHANGES_REQUIRED", "Second round finding.\n")]}
        output, error = self.plan_review()
        self.assertIsNone(error, f"{MARK} a rejected rereview is revised, not stopped")
        _, first, _ = self.below(output, "[TESTER] CHANGES_REQUIRED", 0)
        _, second, _ = self.below(output, "[TESTER] CHANGES_REQUIRED", 1)
        self.assertEqual(first, ["  First round finding."], f"{MARK} the review report below the review line")
        self.assertEqual(second, ["  Second round finding."], f"{MARK} the rereview report below the rereview line")

    def stalled(self, verdict):
        report = f"Cannot decide ({verdict.lower()}): the snapshot lacks the fixture.\n"
        self.providers.script = {("review", "tester"): [(verdict, report)]}
        output, error = self.plan_review()
        self.assertIsInstance(error, Blocked, f"{MARK} a {verdict} plan review stops the task")
        self.assertIn("Independent review requires more evidence", str(error), f"{MARK} the existing stop message")
        _, block, _ = self.below(output, f"[TESTER] {verdict}")
        self.assertEqual(block, ["  " + report.strip()], f"{MARK} the {verdict} report is printed before the stop")
        self.assertEqual(len(self.findings_said()), 1, f"{MARK} one progress.say call for the {verdict} review")

    def test_a_blocked_plan_review_shows_its_report_before_the_stop(self):
        self.stalled("BLOCKED")

    def test_an_unverified_plan_review_shows_its_report_before_the_stop(self):
        self.stalled("UNVERIFIED")


class FinalReviewFindingsTest(ReviewFindingsFixture):
    def test_a_code_review_with_a_correction_left_shows_its_report_before_the_correction(self):
        self.providers.script = {
            ("review", "tester"): [("APPROVED", "Tester APPROVED-SENTINEL.\n")],
            ("review", "architect"): [("APPROVED", "Architect APPROVED-SENTINEL.\n")],
            ("final-review", "code_reviewer"): [("CHANGES_REQUIRED", "Missing null check in P.kt.\n"),
                                                ("APPROVED", "Final APPROVED-SENTINEL.\n")]}
        self.quality.green_queue = [True, True]
        output, error = self.final_review()
        self.assertIsNone(error, f"{MARK} the correction runs and the task reaches final approval")
        _, block, start = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        self.assertEqual(block, ["  Missing null check in P.kt."], f"{MARK} the report directly below the result line")
        lines = output.splitlines()
        correct = [index for index, line in enumerate(lines) if line.startswith("[MODEL] F001 · correct")]
        self.assertTrue(correct and correct[0] > start + len(block), f"{MARK} the report precedes the correction")
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the run goes on as before")
        # Approved reviews print nothing new.
        self.assertNotIn("APPROVED-SENTINEL", self.plan_output + output, f"{MARK} approved reports are not printed")
        for role in ("ARCHITECT", "TESTER"):
            _, quiet, _ = self.below(self.plan_output, f"[{role}] APPROVED")
            self.assertEqual(quiet, [], f"{MARK} nothing new below an approved {role} line")
        _, quiet, _ = self.below(output, "[MODEL] final-review · APPROVED")
        self.assertEqual(quiet, [], f"{MARK} nothing new below an approved final review")
        self.assertEqual(len(self.findings_said()), 1, f"{MARK} one progress.say call for the one rejection")

    def test_a_code_review_with_no_correction_left_shows_its_report_before_the_stop(self):
        self.cfg["verrun"]["max_correction_iterations"] = 0
        self.providers.script = {("final-review", "code_reviewer"): [("CHANGES_REQUIRED", "Out of budget finding.\n")]}
        output, error = self.final_review()
        self.assertIsInstance(error, Blocked, f"{MARK} the task stops on the correction limit")
        self.assertIn("Correction limit reached", str(error), f"{MARK} the existing stop message")
        _, block, _ = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        self.assertEqual(block, ["  Out of budget finding."], f"{MARK} the report is on screen at the stop")

    def test_a_blocked_code_review_shows_its_report_before_the_stop(self):
        self.providers.script = {("final-review", "code_reviewer"): [("BLOCKED", "Needs the integration log.\n")]}
        output, error = self.final_review()
        self.assertIsInstance(error, Blocked, f"{MARK} a BLOCKED final review stops the task")
        self.assertIn("Final review requires more evidence", str(error), f"{MARK} the existing stop message")
        _, block, _ = self.below(output, "[MODEL] final-review · BLOCKED")
        self.assertEqual(block, ["  Needs the integration log."], f"{MARK} the report is on screen at the stop")

    def test_a_rejected_security_review_shows_its_report(self):
        self.providers.risk = "security"
        self.providers.script = {("final-review", "security_reviewer"): [("CHANGES_REQUIRED",
                                                                           "Header value is logged unmasked.\n")]}
        self.quality.green_queue = [True, True]
        output, error = self.final_review()
        self.assertIsNone(error, f"{MARK} the security correction runs and the task reaches final approval")
        _, block, _ = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        self.assertEqual(block, ["  Header value is logged unmasked."], f"{MARK} the security report below its line")


class LearningFinalReviewTest(unittest.TestCase):
    """The final-review setup of test_learning_candidates.LearningReviewTest: test_intake's fake stages and gates."""
    below = ReviewFindingsFixture.below

    def learning_flow(self, report=None):
        fixture = test_intake.PhaseThreeTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        # Parallel plan reviews print in completion order; two runs are compared line by line.
        fixture.cfg["verrun"]["parallel_reviews"] = False
        original = fixture.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            stage = result.data["stage"]
            if report is not None and stage in REVIEW_STAGES:
                result.data["report"] = report
            if stage == "final-review":
                result.data["learning_candidates"] = [{"title": "Fixture", "rule": "Fix the fixture."}]
            return result

        fixture.providers.invoke = invoke
        with redirect_stdout(StringIO()) as output:
            flow = fixture.approved_flow()
        return flow, output.getvalue()

    def advance(self, flow):
        with redirect_stdout(StringIO()) as output:
            try:
                flow.advance()
            except Blocked as error:
                return output.getvalue(), error
        return output.getvalue(), None

    def test_an_all_approved_run_prints_exactly_the_current_output(self):
        plain, plain_plan = self.learning_flow()
        quiet, quiet_plan = self.learning_flow(SENTINEL)
        outputs = []
        for flow, plan in ((plain, plain_plan), (quiet, quiet_plan)):
            final, error = self.advance(flow)
            self.assertIsNone(error, f"{MARK} an all-approved run is not stopped")
            self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the run reaches final approval")
            outputs.append(normalized(plan + final, flow.root))
        self.assertNotIn("NOT-FOR-SCREEN", outputs[1], f"{MARK} approved reports are not printed")
        self.assertEqual(outputs[1], outputs[0], f"{MARK} an all-approved run prints exactly the current output")
        rejected, _ = self.learning_flow(SENTINEL)
        rejected.providers.forced_verdicts["final-review"] = "BLOCKED"
        output, error = self.advance(rejected)
        self.assertIsInstance(error, Blocked, f"{MARK} a BLOCKED final review stops the task")
        _, block, _ = self.below(output, "[MODEL] final-review · BLOCKED")
        self.assertEqual(block, indented(SENTINEL.strip().split("\n")),
                         f"{MARK} the same report is printed once the review does not approve")

    def test_inconclusive_code_reviews_print_their_report_before_the_stop(self):
        for verdict in ("BLOCKED", "UNVERIFIED"):
            flow, _ = self.learning_flow("Needs the integration log.\n")
            flow.providers.forced_verdicts["final-review"] = verdict
            output, error = self.advance(flow)
            self.assertIsInstance(error, Blocked, f"{MARK} a {verdict} final review stops the task")
            self.assertIn("Final review requires more evidence", str(error), f"{MARK} the existing stop message")
            _, block, _ = self.below(output, f"[MODEL] final-review · {verdict}")
            self.assertEqual(block, ["  Needs the integration log."], f"{MARK} the {verdict} report is on screen")
            self.assertFalse(flow.data.get("learning_candidates"), f"{MARK} learning handling is unchanged")
            output, error = self.advance(flow)
            self.assertIsNone(error, f"{MARK} the next final review approves")
            _, block, _ = self.below(output, "[MODEL] final-review · APPROVED")
            self.assertEqual(block, [], f"{MARK} nothing new below an approved final review")
            self.assertNotIn("integration log", output, f"{MARK} an approved report is not printed")


class FindingsTextTest(ReviewFindingsFixture):
    def test_a_60_line_report_shows_40_lines_and_a_cut_line_naming_the_path(self):
        report = "\n".join(f"line {n:02d}" for n in range(1, 61)) + "\n"
        output, header, block = self.blocked_tester(report)
        shown = header.rsplit(" · ", 1)[1]
        self.assertEqual(block[:LIMIT_LINES], [f"  line {n:02d}" for n in range(1, 41)], f"{MARK} the first 40 lines")
        self.assertEqual(len(block), LIMIT_LINES + 1, f"{MARK} exactly 40 lines plus one cut line")
        self.assertTrue(block[-1].startswith("  ") and shown in block[-1], f"{MARK} the cut line names {shown}")
        self.assertNotIn("line 41", output, f"{MARK} nothing past the line limit")

    def test_one_line_of_20000_characters_is_cut_to_6000(self):
        output, header, block = self.blocked_tester("x" * 20000 + "\n")
        shown = header.rsplit(" · ", 1)[1]
        self.assertEqual(len(block), 2, f"{MARK} the cut part and one cut line")
        self.assertEqual(block[0], "  " + "x" * LIMIT_CHARS, f"{MARK} at most 6000 characters of the report")
        self.assertTrue(block[1].startswith("  ") and shown in block[1], f"{MARK} the cut line names {shown}")

    def test_40_lines_of_150_characters_are_cut_because_line_breaks_count(self):
        lines = [f"{n:02d}" + "y" * 148 for n in range(1, 41)]
        output, header, block = self.blocked_tester("\n".join(lines) + "\n")
        shown = header.rsplit(" · ", 1)[1]
        self.assertEqual(len(block), LIMIT_LINES + 1, f"{MARK} 40 report lines, the last one cut, and a cut line")
        self.assertEqual(block[:39], indented(lines[:39]), f"{MARK} the first 39 lines fit whole")
        self.assertTrue(lines[39].startswith(block[39][2:]) and len(block[39]) - 2 < 150,
                        f"{MARK} the 40th line is cut where the budget ends")
        kept = sum(len(line) - 2 for line in block[:LIMIT_LINES]) + LIMIT_LINES - 1
        self.assertLessEqual(kept, LIMIT_CHARS, f"{MARK} line breaks count against 6000 characters")
        self.assertTrue(block[-1].startswith("  ") and shown in block[-1], f"{MARK} the cut line names {shown}")

    def test_unsafe_text_is_cleaned_then_redacted(self):
        output, header, block = self.blocked_tester(unsafe_report())
        self.assertEqual(block, UNSAFE_SHOWN, f"{MARK} control characters become ?, a tab four spaces, values masked")
        said = "".join(self.findings_said())
        self.assertTrue(said, f"{MARK} the findings are written with progress.say")
        for raw in ("\x1b", "\r", "\t", "\x9b", "\x7f", test_verrun.FAKE_KEY):
            self.assertNotIn(raw, said, f"{MARK} {raw!r} never reaches the terminal")
            self.assertNotIn(raw, output, f"{MARK} {raw!r} never reaches stdout")

    def test_a_control_character_in_a_url_user_name_cannot_hide_the_password(self):
        # The F012 lesson: redacting before cleaning lets a separator in the user name stop redact from matching.
        # U+2028 is spelled as an escape so that the source holds no literal line separator.
        separators = ("\r", "\x0b", "\x0c", "\x1c", "\x1b", "\x85", "\xa0", " ")
        secret = "pw" + "Synth" + "42x"
        report = "".join(f"url{n} " + "https" + "://" + "us" + separator + "er" + ":" + secret + "@"
                         + f"example.invalid/r{n}\n" for n, separator in enumerate(separators))
        output, header, block = self.blocked_tester(report)
        stored = (self.root / header.rsplit(" · ", 1)[1]).read_bytes().decode()
        self.assertIn(secret, stored, f"{MARK} precondition: storage redaction misses the split credential")
        self.assertEqual(block, [f"  url{n} https://[redacted]example.invalid/r{n}" for n in range(len(separators))],
                         f"{MARK} every printed URL has its credential masked")
        self.assertNotIn(secret, output, f"{MARK} the password never reaches the terminal")

    def test_a_tab_in_a_url_user_name_cannot_hide_the_password(self):
        # A tab becomes four spaces, which redact's user-name match rejects; the printed copy must still mask it.
        secret = "pw" + "Tab" + "Synth" + "7q"
        names = ("us" + "\t" + "er", "u" + "\t" + "s" + "\r" + "er")
        report = "col" + "\t" + "umn\n" + "".join(
            f"url{n} " + "https" + "://" + name + ":" + secret + "@" + f"example.invalid/r{n}\n"
            for n, name in enumerate(names))
        output, header, block = self.blocked_tester(report)
        stored = (self.root / header.rsplit(" · ", 1)[1]).read_bytes().decode()
        self.assertIn(secret, stored, f"{MARK} precondition: storage redaction misses the tab-split credential")
        self.assertEqual(len(block), 1 + len(names), f"{MARK} the report is printed below its verdict line")
        self.assertEqual(block[0], "  col    umn", f"{MARK} a tab elsewhere still becomes four spaces")
        for n, line in enumerate(block[1:]):
            self.assertTrue(line.startswith(f"  url{n} https://") and line.endswith(f"example.invalid/r{n}"),
                            f"{MARK} the URL line keeps its scheme and host: {line!r}")
            self.assertIn("[redacted]", line, f"{MARK} the userinfo with a tab is masked")
        self.assertNotIn(secret, output, f"{MARK} the password never reaches the terminal")
        self.assertNotIn(secret, "".join(self.said), f"{MARK} the password is never passed to progress.say")
        self.assertNotIn("\t", output, f"{MARK} no raw tab reaches the terminal")

    def test_report_md_bytes_and_hash_stay_unchanged(self):
        report, captured = unsafe_report(), {}

        def keep(text):
            if text.startswith("[MODEL] review · BLOCKED"):
                path = self.root / text.rsplit(" · ", 1)[1]
                captured.update(path=path, data=path.read_bytes())

        self.on_say = keep
        output, header, block = self.blocked_tester(report)
        self.assertEqual(block, UNSAFE_SHOWN, f"{MARK} only the printed copy is cleaned and redacted")
        self.assertIn("path", captured, f"{MARK} the review recorded its report")
        after = captured["path"].read_bytes()
        self.assertEqual(after, captured["data"], f"{MARK} report.md bytes are unchanged")
        self.assertEqual(after, redact(report).encode(), f"{MARK} report.md keeps its control characters")
        records = [json.loads(path.read_text()) for path in self.state_path.glob("review-tester-*/result.json")]
        self.assertEqual(len(records), 1, f"{MARK} one tester review run")
        self.assertEqual(sha(after), records[0]["artifact"]["sha256"], f"{MARK} the recorded hash still matches")

    def test_a_stale_report_stops_with_the_existing_message(self):
        self.providers.script = {("review", "tester"): [("BLOCKED", "Original finding.\n")]}

        def overwrite(text):
            if text.startswith("[MODEL] review · BLOCKED"):
                (self.root / text.rsplit(" · ", 1)[1]).write_text("Rewritten after the review.\n")

        self.on_say = overwrite
        output, error = self.plan_review()
        self.assertIsInstance(error, Blocked, f"{MARK} a stale report stops the task")
        self.assertIn("Stale local artifact", str(error), f"{MARK} the report is read with read_artifact, not caught")
        self.assertNotIn("Rewritten after the review", output, f"{MARK} a stale report is never printed")


if __name__ == "__main__":
    unittest.main()
