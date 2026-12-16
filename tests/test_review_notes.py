"""F025: the final code and security reviews may mark a finding as a note that needs no correction round.

The engine, not the model, decides the verdict from the findings. The workflow runs with the scripted fake providers of
test_review_findings (test_verrun's fake providers and gates): no model, network or CLI is used. Credential-shaped
values are built from parts.
"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_intake
import test_review_findings
import test_verrun
from verrun import views
from verrun.core import Blocked

MARK = "[F025 regression]"
PROMPT = Path(__file__).resolve().parents[1] / "src/verrun/prompts/final-review-notes.txt"
CODE, SECURITY = ("final-review", "code_reviewer"), ("final-review", "security_reviewer")
CODE_SOURCE = "The final review requires changes."
SECURITY_SOURCE = "The final security review requires changes."
REFUSED = "task/input hashes differ"
REPORT = "Reviewer report REPORT-SENTINEL.\n"
CLEAN = "Clean.\n"
NOTE = {"text": "Rename helper for clarity", "severity": "note"}
BLOCKING = {"text": "Missing null check in P.kt", "severity": "blocking"}
SECURITY_NOTE = {"text": "Comment wording in the redaction helper", "severity": "note"}
DEFECT = {"text": "Header logged unmasked", "severity": "note", "security": True}


def note(text):
    return {"text": text, "severity": "note"}


class NotesProviders(test_review_findings.ScriptedProviders):
    """Script items are (verdict, report, findings) or (verdict, report, findings, extra fields).

    findings None leaves the key out of the answer, as every final reviewer did before F025."""

    def __init__(self):
        super().__init__()
        self.prompts = []

    def invoke(self, role, model, prompt, cwd, schema):
        result = test_verrun.FakeProviders.invoke(self, role, model, prompt, cwd, schema)
        stage = result.data["stage"]
        self.prompts.append((stage, role, prompt))
        if stage == "refine":
            result.data["refinement"]["risk"] = self.risk
        answers = self.script.get((stage, role))
        if answers:
            verdict, report, findings, *extra = answers.pop(0)
            result.data["verdict"], result.data["report"] = verdict, report
            if findings is not None:
                result.data["findings"] = deepcopy(findings)
            for fields in extra:
                result.data.update(fields)
        return result


class NotesFixture(test_review_findings.ReviewFindingsFixture):
    def setUp(self):
        super().setUp()
        self.providers = NotesProviders()
        self.quality.green_queue = [True, True]

    def below(self, output, header, nth=0):
        """The nth line that starts with header, the indented or empty lines directly below it, and its index."""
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

    def review_run(self, script, risk="normal"):
        self.providers.risk = risk
        self.providers.script = script
        return self.final_review()

    def calls(self):
        return [(stage, role) for stage, role, _ in self.providers.calls]

    def corrections(self):
        return [call for call in self.calls() if call[0] == "correct"]

    def sources(self):
        return [item["source"] for item in self.flow.data.get("correction_history", [])]

    def approved(self, error):
        self.assertIsNone(error, f"{MARK} the review is not stopped: {error}")
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task reaches final approval")

    def corrected_once(self, error, source):
        self.approved(error)
        self.assertEqual(len(self.corrections()), 1, f"{MARK} exactly one correction round ran")
        self.assertEqual(self.sources(), [source], f"{MARK} the correction names its source")

    def not_corrected(self):
        self.assertEqual(self.corrections(), [], f"{MARK} no correction round ran")
        self.assertEqual(self.flow.data["corrections"], 0, f"{MARK} no correction was counted")

    def printed(self, block, text):
        return [line for line in block if line.startswith("  ") and text in line]

    def refused(self, error, what):
        self.assertIsInstance(error, Blocked, f"{MARK} {what} stops the task")
        self.assertNotIn(REFUSED, str(error), f"{MARK} the findings field is accepted; {what} is refused on its own")
        self.assertEqual(self.flow.data["stage"], "FINAL_REVIEW", f"{MARK} {what} leaves the task in final review")
        self.assertEqual(self.corrections(), [], f"{MARK} {what} starts no correction")

    def stored_text(self):
        return "".join(path.read_bytes().decode(errors="replace")
                       for path in self.state_path.rglob("*") if path.is_file())


class CodeReviewNotesTest(NotesFixture):
    def test_a_changes_required_review_with_only_notes_is_approved_without_a_correction(self):
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, [NOTE])]})
        self.approved(error)
        self.not_corrected()
        _, block, _ = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        shown = self.printed(block, NOTE["text"])
        self.assertEqual(len(shown), 1, f"{MARK} the note is printed once, indented below the result line")
        self.assertIn("note", shown[0], f"{MARK} the printed finding names its severity")
        self.assertNotIn("REPORT-SENTINEL", output, f"{MARK} the report of an effective approval is not printed")
        self.assertIn("every finding is a note", output, f"{MARK} the engine says why the review counts as approved")
        stored = self.load().data["final_review"]
        self.assertEqual(stored["verdict"], "APPROVED", f"{MARK} the stored verdict is the engine's")
        self.assertEqual(stored.get("returned_verdict"), "CHANGES_REQUIRED", f"{MARK} the model's answer is kept")
        self.assertEqual(stored.get("findings"), [NOTE], f"{MARK} the notes are kept with the review")

    def test_an_approved_review_with_notes_prints_and_keeps_them(self):
        output, error = self.review_run({CODE: [("APPROVED", REPORT, [NOTE])]})
        self.approved(error)
        self.not_corrected()
        _, block, _ = self.below(output, "[MODEL] final-review · APPROVED")
        self.assertEqual(len(self.printed(block, NOTE["text"])), 1, f"{MARK} the note is printed below the line")
        self.assertNotIn("REPORT-SENTINEL", output, f"{MARK} an approved report is still not printed")
        self.assertNotIn("every finding is a note", output, f"{MARK} the verdict was not changed")
        stored = self.flow.data["final_review"]
        self.assertEqual(stored.get("findings"), [NOTE], f"{MARK} the notes are kept with the review")
        self.assertNotIn("returned_verdict", stored, f"{MARK} no returned verdict when the engine agrees")

    def test_an_approved_review_with_a_blocking_finding_runs_a_correction_round(self):
        output, error = self.review_run({CODE: [("APPROVED", REPORT, [BLOCKING]), ("APPROVED", CLEAN, [])]})
        self.corrected_once(error, CODE_SOURCE)
        _, block, start = self.below(output, "[MODEL] final-review · APPROVED")
        self.assertTrue(self.printed(block, BLOCKING["text"]), f"{MARK} the blocking finding is printed")
        self.assertIn("counted as CHANGES_REQUIRED", output, f"{MARK} the engine says why the approval does not count")
        lines = output.splitlines()
        correct = [index for index, line in enumerate(lines) if line.startswith("[MODEL] F001 · correct")]
        self.assertTrue(correct and correct[0] > start, f"{MARK} the correction follows the review")
        reason = self.flow.data["correction_history"][-1]["reason"]
        self.assertIn(BLOCKING["text"], reason, f"{MARK} the writer is told the blocking finding")
        stored = self.flow.data["final_review"]
        self.assertEqual(stored["verdict"], "APPROVED", f"{MARK} the second review approves")
        self.assertNotIn("findings", stored, f"{MARK} an empty list stores no findings")

    def test_one_blocking_finding_among_notes_keeps_changes_required(self):
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, [NOTE, BLOCKING]),
                                                ("APPROVED", CLEAN, [])]})
        self.corrected_once(error, CODE_SOURCE)
        _, block, _ = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        self.assertIn("  Reviewer report REPORT-SENTINEL.", block, f"{MARK} the report of a rejection is printed")
        blocking = [index for index, line in enumerate(block) if BLOCKING["text"] in line]
        notes = [index for index, line in enumerate(block) if NOTE["text"] in line]
        self.assertTrue(blocking and notes, f"{MARK} both findings are printed: {block}")
        self.assertLess(blocking[0], notes[0], f"{MARK} blocking findings are printed first")


class SecurityReviewNotesTest(NotesFixture):
    def test_security_changes_required_with_only_notes_goes_on_to_the_code_review(self):
        output, error = self.review_run({SECURITY: [("CHANGES_REQUIRED", REPORT, [SECURITY_NOTE])]}, "security")
        self.approved(error)
        self.not_corrected()
        self.assertIn(CODE, self.calls(), f"{MARK} the code review runs after the security review")
        _, block, _ = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        self.assertEqual(len(self.printed(block, SECURITY_NOTE["text"])), 1, f"{MARK} the note is printed")
        stored = self.load().data["security_final_review"]
        self.assertEqual(stored["verdict"], "APPROVED", f"{MARK} the stored security verdict is the engine's")
        self.assertEqual(stored.get("returned_verdict"), "CHANGES_REQUIRED", f"{MARK} the model's answer is kept")
        self.assertEqual(stored.get("findings"), [SECURITY_NOTE], f"{MARK} the notes are kept with the review")

    def test_a_security_defect_marked_as_a_note_on_an_approval_still_forces_a_correction(self):
        output, error = self.review_run({SECURITY: [("APPROVED", REPORT, [DEFECT]), ("APPROVED", CLEAN, [])]},
                                        "security")
        self.corrected_once(error, SECURITY_SOURCE)
        _, block, _ = self.below(output, "[MODEL] final-review · APPROVED")
        shown = self.printed(block, DEFECT["text"])
        self.assertEqual(len(shown), 1, f"{MARK} the security defect is printed")
        self.assertIn("blocking", shown[0], f"{MARK} a security defect is shown as blocking, never as a note")
        self.assertIn("security", shown[0], f"{MARK} the printed finding says it is a security defect")

    def test_a_security_defect_among_notes_is_never_downgraded(self):
        output, error = self.review_run({SECURITY: [("CHANGES_REQUIRED", REPORT, [SECURITY_NOTE, DEFECT]),
                                                    ("APPROVED", CLEAN, [])]}, "security")
        self.corrected_once(error, SECURITY_SOURCE)
        self.assertNotIn("every finding is a note", output, f"{MARK} a security defect is not counted as a note")

    def test_the_code_reviewer_cannot_send_the_security_flag(self):
        flagged = {**NOTE, "security": False}
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, [flagged])]})
        self.refused(error, "a security flag from the code reviewer")

    def test_a_security_flag_must_be_a_bool(self):
        flagged = {**SECURITY_NOTE, "security": "true"}
        output, error = self.review_run({SECURITY: [("CHANGES_REQUIRED", REPORT, [flagged])]}, "security")
        self.refused(error, "a security flag that is not a bool")
        self.assertNotIn(CODE, self.calls(), f"{MARK} the code review does not run")


class UnchangedVerdictsTest(NotesFixture):
    def test_an_empty_list_keeps_an_approval_exactly_as_today(self):
        output, error = self.review_run({CODE: [("APPROVED", REPORT, [])]})
        self.approved(error)
        self.not_corrected()
        _, block, _ = self.below(output, "[MODEL] final-review · APPROVED")
        self.assertEqual(block, [], f"{MARK} nothing new below an approval without notes")
        self.assertEqual(self.findings_said(), [], f"{MARK} no findings are written with progress.say")
        self.assertNotIn("REPORT-SENTINEL", output, f"{MARK} an approved report is not printed")
        stored = self.flow.data["final_review"]
        self.assertFalse({"findings", "returned_verdict"} & set(stored), f"{MARK} nothing new is stored")

    def test_an_empty_list_keeps_changes_required_as_a_correction(self):
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, []), ("APPROVED", CLEAN, [])]})
        self.corrected_once(error, CODE_SOURCE)
        _, block, _ = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        self.assertEqual(block, ["  Reviewer report REPORT-SENTINEL."], f"{MARK} only the report, as today")

    def test_a_missing_list_works_as_today(self):
        # A regression guard: passes before and after the change.
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, None), ("APPROVED", CLEAN, None)]})
        self.corrected_once(error, CODE_SOURCE)
        _, block, _ = self.below(output, "[MODEL] final-review · CHANGES_REQUIRED")
        self.assertEqual(block, ["  Reviewer report REPORT-SENTINEL."], f"{MARK} only the report, as today")
        _, block, _ = self.below(output, "[MODEL] final-review · APPROVED")
        self.assertEqual(block, [], f"{MARK} nothing new below the approval")
        self.assertNotIn("findings", self.flow.data["final_review"], f"{MARK} a missing list stores no findings")

    def stalled(self, key, verdict, findings, message, risk="normal"):
        output, error = self.review_run({key: [(verdict, REPORT, findings)]}, risk)
        self.assertIsInstance(error, Blocked, f"{MARK} a {verdict} final review stops the task")
        self.assertIn(message, str(error), f"{MARK} the existing stop message for {verdict} with {findings}")
        self.assertEqual(self.corrections(), [], f"{MARK} a {verdict} review starts no correction")
        self.assertNotEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} notes never approve it")
        _, block, _ = self.below(output, f"[MODEL] final-review · {verdict}")
        self.assertIn("  Reviewer report REPORT-SENTINEL.", block, f"{MARK} the report is on screen at the stop")
        return output

    def test_a_blocked_code_review_with_an_empty_list_stops_as_today(self):
        self.stalled(CODE, "BLOCKED", [], "Final review requires more evidence")

    def test_a_blocked_code_review_with_only_notes_stops_as_today(self):
        self.stalled(CODE, "BLOCKED", [NOTE], "Final review requires more evidence")

    def test_an_unverified_code_review_with_a_blocking_finding_stops_as_today(self):
        self.stalled(CODE, "UNVERIFIED", [BLOCKING], "Final review requires more evidence")

    def test_an_unverified_code_review_without_a_list_stops_as_today(self):
        # A regression guard: passes before and after the change.
        self.stalled(CODE, "UNVERIFIED", None, "Final review requires more evidence")

    def test_a_blocked_security_review_with_only_notes_stops_as_today(self):
        self.stalled(SECURITY, "BLOCKED", [SECURITY_NOTE], "Final security review requires more evidence", "security")
        self.assertNotIn(CODE, self.calls(), f"{MARK} the code review does not run")

    def test_an_unverified_security_review_with_an_empty_list_stops_as_today(self):
        self.stalled(SECURITY, "UNVERIFIED", [], "Final security review requires more evidence", "security")
        self.assertNotIn(CODE, self.calls(), f"{MARK} the code review does not run")


class FindingValidationTest(NotesFixture):
    def refused_each(self, key, bad, risk="normal"):
        """Each bad findings value in turn: the step stops, the task stays in final review and is resumed."""
        self.providers.risk = risk
        self.providers.script = {key: [("CHANGES_REQUIRED", REPORT, value) for value in bad]}
        outputs = []
        for index, value in enumerate(bad):
            output, error = self.final_review() if index == 0 else self.run_step(self.flow.advance)
            outputs.append(output)
            self.refused(error, f"findings {value!r}")
        return "".join(outputs)

    def test_malformed_findings_are_refused(self):
        bad = [[{"text": "Rename", "severity": "minor"}], [{"text": "Rename", "severity": "NOTE"}],
               [{"text": "Rename"}], [{"severity": "note"}], [note("")], [{"text": 7, "severity": "note"}],
               [{**NOTE, "category": "style"}], ["Rename helper"], NOTE, [note("x" * 2001)],
               [note(f"Point {n}") for n in range(51)], [note(" \n\t ")]]
        self.refused_each(CODE, bad)

    def test_control_characters_in_a_finding_are_refused_and_never_printed(self):
        raws = ("\x1b", "\x00", "\u202e", "​", "\x7f", "\x9b")
        bad = [[note("Colour " + raw + "[31m red")] for raw in raws]
        output = self.refused_each(CODE, bad)
        for raw in raws:
            self.assertNotIn(raw, output, f"{MARK} {raw!r} never reaches the terminal")
            self.assertNotIn(raw, "".join(self.said), f"{MARK} {raw!r} is never passed to progress.say")

    def test_a_credential_shaped_finding_is_kept_without_the_credential(self):
        secret = test_verrun.FAKE_KEY
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, [note("Token " + secret + " is logged")])]})
        self.approved(error)
        self.assertEqual(self.flow.data["final_review"]["findings"], [note("Token [redacted] is logged")],
                         f"{MARK} the finding keeps its meaning")
        self.assertNotIn(secret, output, f"{MARK} the value never reaches the terminal")
        self.assertNotIn(secret, "".join(self.said), f"{MARK} the value is never passed to progress.say")
        self.assertNotIn(secret, self.stored_text(), f"{MARK} the value is never stored")

    def test_a_credential_in_a_security_finding_url_is_redacted_and_the_defect_still_blocks(self):
        secret = "pw" + "Synth" + "42x"
        text = "Leak at " + "https" + "://" + "fixture" + ":" + secret + "@" + "example.invalid/r"
        output, error = self.review_run({SECURITY: [("APPROVED", REPORT, [{**DEFECT, "text": text}]),
                                                    ("APPROVED", CLEAN, [])]}, "security")
        self.corrected_once(error, SECURITY_SOURCE)
        self.assertIn("Leak at https://[redacted]example.invalid/r", output, f"{MARK} the defect is shown without it")
        self.assertNotIn(secret, output + "".join(self.said), f"{MARK} the password never reaches the terminal")
        self.assertNotIn(secret, self.stored_text(), f"{MARK} the password is never stored")

    def test_the_credential_stop_names_the_finding(self):
        self.providers.script = {CODE: [("APPROVED", REPORT, [note(test_verrun.FAKE_KEY + " .")])]}
        output, error = self.final_review()
        self.refused(error, "a finding that is nothing but a credential")
        self.assertIn("Credential-shaped", str(error), f"{MARK} the stop names the credential-shaped finding")

    def test_ten_notes_of_300_characters_are_accepted_and_printed_whole(self):
        texts = [f"n{n:02d} " + "x" * 296 for n in range(10)]
        self.assertEqual({len(text) for text in texts}, {300}, f"{MARK} fixture: each note is at the limit")
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, [note(text) for text in texts])]})
        self.approved(error)
        self.not_corrected()
        for text in texts:
            self.assertIn(text, output, f"{MARK} every note at the limit is printed whole")
        self.assertEqual(self.flow.data["final_review"].get("findings"), [note(text) for text in texts],
                         f"{MARK} every note is kept")


class TestRoutingNotesTest(NotesFixture):
    def test_a_blocking_finding_on_an_approval_sends_requested_test_changes_to_the_test_writer(self):
        requested = []

        def spy(reason, **options):
            requested.append(options)
            raise Blocked("F025 fixture: correction requested")

        self.providers.script = {CODE: [("APPROVED", REPORT, [BLOCKING], {"test_changes_required": True})]}
        with patch.object(self.flow, "correction", spy):
            output, error = self.final_review()
        self.assertEqual(len(requested), 1, f"{MARK} the blocking finding asks for one correction: {error}")
        self.assertTrue(requested[0].get("tests"), f"{MARK} the requested test changes go to the test writer")
        self.assertEqual(requested[0].get("source"), CODE_SOURCE, f"{MARK} the correction names its source")

    def test_notes_only_with_requested_test_changes_approve_without_a_stale_test_flag(self):
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, [NOTE],
                                                 {"test_changes_required": True})]})
        self.approved(error)
        self.not_corrected()
        self.assertNotIn("test_changes", self.flow.data["final_review"], f"{MARK} an approval keeps no test flag")


class ApprovalNotesTest(NotesFixture):
    def approve_final(self):
        with redirect_stdout(StringIO()):
            try:
                return self.flow.approve("final", self.confirm), None
            except Blocked as error:
                return None, error

    def test_the_final_approval_commits_to_the_notes(self):
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, [NOTE])]})
        self.approved(error)
        self.assertIn("final_findings", self.flow.approval_value("final"), f"{MARK} the notes are bound")
        approved, error = self.approve_final()
        self.assertTrue(approved, f"{MARK} a review with only notes can be approved: {error}")
        self.assertTrue(self.flow.has_approval("final"), f"{MARK} the approval holds")
        stored = self.flow.data["final_review"]
        stored["findings"][0]["text"] = "Rename helper for brevity"
        self.assertFalse(self.flow.has_approval("final"), f"{MARK} a changed note invalidates the approval")
        stored["findings"][0]["text"] = NOTE["text"]
        self.assertTrue(self.flow.has_approval("final"), f"{MARK} the binding is deterministic")
        stored["returned_verdict"] = "APPROVED"
        self.assertFalse(self.flow.has_approval("final"), f"{MARK} a changed returned verdict invalidates it")

    def test_the_final_approval_commits_to_the_security_notes(self):
        output, error = self.review_run({SECURITY: [("CHANGES_REQUIRED", REPORT, [SECURITY_NOTE])]}, "security")
        self.approved(error)
        self.assertIn("security_findings", self.flow.approval_value("final"), f"{MARK} the security notes are bound")
        approved, error = self.approve_final()
        self.assertTrue(approved, f"{MARK} a security review with only notes can be approved: {error}")
        self.flow.data["security_final_review"]["findings"][0]["text"] = "Another wording"
        self.assertFalse(self.flow.has_approval("final"), f"{MARK} a changed security note invalidates it")

    def test_a_review_without_findings_keeps_its_approval_value(self):
        # A regression guard: passes before and after the change.
        output, error = self.review_run({}, "security")
        self.approved(error)
        value = self.flow.approval_value("final")
        self.assertFalse({"final_findings", "security_findings"} & set(value), f"{MARK} no new binding keys")
        approved, error = self.approve_final()
        self.assertTrue(approved, f"{MARK} the approval works as today: {error}")

    def test_a_stored_blocking_finding_cannot_be_approved(self):
        output, error = self.review_run({})
        self.approved(error)
        self.flow.data["final_review"]["findings"] = [dict(BLOCKING)]
        approved, error = self.approve_final()
        self.assertIsInstance(error, Blocked, f"{MARK} the final gate refuses a blocking finding")
        self.assertNotIn("final", self.flow.data["approvals"], f"{MARK} no final approval is stored")
        self.assertEqual(self.flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the task is not completed")

    def test_a_stored_blocking_security_finding_cannot_be_approved(self):
        output, error = self.review_run({}, "security")
        self.approved(error)
        self.flow.data["security_final_review"]["findings"] = [{**DEFECT, "severity": "blocking"}]
        approved, error = self.approve_final()
        self.assertIsInstance(error, Blocked, f"{MARK} the final gate refuses a blocking security finding")
        self.assertNotIn("final", self.flow.data["approvals"], f"{MARK} no final approval is stored")

    def summary(self):
        return views.approval_summary(self.flow, "final", self.flow.approval_value("final"))

    def test_the_final_approval_view_shows_the_returned_verdict_and_the_notes(self):
        output, error = self.review_run({SECURITY: [("CHANGES_REQUIRED", REPORT, [SECURITY_NOTE])],
                                         CODE: [("CHANGES_REQUIRED", REPORT, [NOTE])]}, "security")
        self.approved(error)
        text = self.summary()
        self.assertIsNotNone(text, f"{MARK} the final approval view is shown")
        self.assertIn(NOTE["text"], text, f"{MARK} the owner sees the code review note before approving")
        self.assertIn(SECURITY_NOTE["text"], text, f"{MARK} the owner sees the security note before approving")
        self.assertIn("CHANGES_REQUIRED", text, f"{MARK} the owner sees what the reviewer returned")

    def test_the_final_approval_view_is_unchanged_without_findings(self):
        # A regression guard: passes before and after the change.
        output, error = self.review_run({}, "security")
        self.approved(error)
        text = self.summary()
        self.assertIn("Final review: APPROVED · security review APPROVED", text, f"{MARK} the current line")
        self.assertNotIn("CHANGES_REQUIRED", text, f"{MARK} nothing about a returned verdict")


class PromptNotesTest(NotesFixture):
    def test_both_final_reviewers_get_the_notes_wording_and_plan_reviews_do_not(self):
        self.assertTrue(PROMPT.is_file(), f"{MARK} the notes wording is a prompt file of its own")
        wording = PROMPT.read_text()
        self.assertIn("security", wording.lower(), f"{MARK} the wording covers security defects")
        first = next(line.strip() for line in wording.splitlines() if line.strip())
        output, error = self.review_run({}, "security")
        self.approved(error)
        for key in (CODE, SECURITY):
            prompts = [prompt for stage, role, prompt in self.providers.prompts if (stage, role) == key]
            self.assertTrue(prompts and all(first in prompt for prompt in prompts),
                            f"{MARK} the {key[1]} is told about notes")
        plan = [prompt for stage, _, prompt in self.providers.prompts if stage in {"review", "rereview"}]
        self.assertTrue(plan, f"{MARK} fixture: the plan was reviewed")
        self.assertFalse(any(first in prompt for prompt in plan), f"{MARK} plan reviews do not change")


class IdenticalOutputTest(unittest.TestCase):
    """The final-review setup of test_review_findings.LearningFinalReviewTest: test_intake's fake stages and gates."""

    def learning_flow(self, findings):
        fixture = test_intake.PhaseThreeTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.cfg["verrun"]["parallel_reviews"] = False
        original = fixture.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "final-review":
                result.data["learning_candidates"] = [{"title": "Fixture", "rule": "Fix the fixture."}]
                if findings is not None:
                    result.data["findings"] = deepcopy(findings)
            return result

        fixture.providers.invoke = invoke
        with redirect_stdout(StringIO()) as output:
            flow = fixture.approved_flow()
        return flow, output.getvalue()

    def test_an_approval_with_an_empty_list_prints_exactly_the_current_output(self):
        outputs = []
        for findings in (None, []):
            flow, plan = self.learning_flow(findings)
            with redirect_stdout(StringIO()) as final:
                try:
                    flow.advance()
                    error = None
                except Blocked as stop:
                    error = stop
            self.assertIsNone(error, f"{MARK} an approval with findings {findings!r} is not stopped")
            self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED", f"{MARK} the run reaches final approval")
            outputs.append(test_review_findings.normalized(plan + final.getvalue(), flow.root))
        self.assertEqual(outputs[1], outputs[0], f"{MARK} an approval without notes prints nothing new")


if __name__ == "__main__":
    unittest.main()
