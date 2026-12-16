"""F029: a formatting defect in a review finding is repaired; a defect in its structure still stops the review.

The workflow runs with the scripted fake providers of test_review_notes: no model, network or CLI is used.
Credential-shaped values are built from parts.
"""
import json
import unittest

from test_review_notes import CLEAN, CODE, CODE_SOURCE, DEFECT, REPORT, SECURITY, SECURITY_SOURCE, NotesFixture, note
from verrun import views
from verrun.core import Blocked
from verrun.rules import FINDING_ACCEPTED, FINDING_MAX, FINDINGS_ACCEPTED, FINDINGS_MAX, validate_findings

MARK = "[F029 regression]"


def blocking(text):
    return {"text": text, "severity": "blocking"}


def secret():
    return "synthetic" * 4


class FindingFormTest(NotesFixture):
    def kept(self, findings, **script):
        """The stored findings of a code review with only notes that reaches final approval, and what was printed."""
        output, error = self.review_run({CODE: [("CHANGES_REQUIRED", REPORT, findings)]}, **script)
        self.assertIsNone(error, f"{MARK} the form of a finding does not stop the task: {error}")
        self.approved(error)
        return self.flow.data["final_review"]["findings"], output

    def test_white_space_and_line_breaks_become_one_space(self):
        raw = "  First line\r\n\n\tsecond   third\x85 "
        stored, output = self.kept([note(raw)])
        self.assertEqual(stored, [note("First line second third")], f"{MARK} one plain line is kept")
        self.assertIn("- note: First line second third", output, f"{MARK} and shown")

    def test_a_multiline_blocking_finding_still_starts_a_correction(self):
        output, error = self.review_run({CODE: [("APPROVED", REPORT, [blocking("Null check\nmissing")]),
                                                ("APPROVED", CLEAN, [])]})
        self.corrected_once(error, CODE_SOURCE)
        told = [prompt for stage, _, prompt in self.providers.prompts if stage == "correct"]
        self.assertIn("- Null check missing", told[0], f"{MARK} the developer gets the finding")

    def test_a_long_finding_is_kept_whole_and_shown_cut(self):
        text = "start " + "x" * (FINDING_ACCEPTED - 10) + " end"
        stored, output = self.kept([note(text)])
        self.assertEqual(stored, [note(text)], f"{MARK} nothing of it is lost")
        self.assertIn(text[:FINDING_MAX] + " [cut]", output, f"{MARK} the terminal shows its start and says so")
        self.assertNotIn(text[:FINDING_MAX + 1], output, f"{MARK} and no more")
        lines = "\n".join(views.note_lines("Notes", self.flow.data["final_review"]))
        self.assertIn(text[:FINDING_MAX] + " [cut]", lines, f"{MARK} the approval view does the same")
        for place in (output, lines):
            self.assertRegex(place, r"whole in \S*final-review-code_reviewer-\S+/result\.json", f"{MARK} and names the file")

    def test_a_blocking_finding_after_the_shown_ones_decides_the_verdict(self):
        many = [note(f"Point {number} " + "x" * 250) for number in range(FINDINGS_ACCEPTED - 1)]
        self.assertGreater(len(many), FINDINGS_MAX, f"{MARK} fixture: more than a reviewer is asked for")
        output, error = self.review_run({CODE: [("APPROVED", REPORT, [*many, blocking("The last one blocks")]),
                                                ("APPROVED", CLEAN, [])]})
        self.corrected_once(error, CODE_SOURCE)
        shown = output.split("Review findings:", 1)[1]
        self.assertLess(shown.index("The last one blocks"), shown.index("Point 0"), f"{MARK} blocking ones come first")
        self.assertIn("[report cut; full text in ", shown, f"{MARK} the cut is announced")
        self.assertIn("/result.json]", shown, f"{MARK} with the file that holds every finding")

    def test_the_call_record_keeps_every_finding(self):
        many = [note(f"Point {number}") for number in range(30)]
        stored, _ = self.kept(many)
        self.assertEqual(stored, many, f"{MARK} the review keeps all of them")
        record = json.loads((self.state_path / self.flow.data["final_review"]["artifact"]["path"]).with_name(
            "result.json").read_text())
        self.assertEqual(record["findings"], many, f"{MARK} and so does the record of the call")

    def test_a_credential_with_a_line_break_inside_is_redacted_whole(self):
        half = "q7w9k2" * 3  # unlike any word of the project, so a part of it is found wherever it is
        key, url = "sk-" + half, "https" + "://"
        texts = {"key": "Key sk-" + half[:6] + "\n" + half + "\nin log", "long first half": "Key " + key + "\t" + half,
                 "indented": "Key " + key + "\n    " + half, "space before": "Key " + key + " \r\n" + half,
                 "after a break": "The key is\n" + key + "\n" + half, "three parts": "Key sk-\n" + half + "\n\n" + half,
                 "bearer": "Header Bearer " + half + half + "\n" + half, "in the label": "Header Bea\nrer " + half + half,
                 "after the label": "Header Bearer\n" + half + half,
                 "after the label and later": "Header Bearer\n" + half + half + "\n" + half,
                 "after the label and early": "Header bearer \n" + half + "\n" + half, "password": "At " + url + "user:" + half + "\n" + half + "@host.invalid/x",
                 "after the scheme": "At " + url + "\nuser:" + half + "@host.invalid/x"}
        findings = [blocking(text) for text in texts.values()]
        output, error = self.review_run({CODE: [("APPROVED", REPORT, findings), ("APPROVED", CLEAN, [])]})
        self.corrected_once(error, CODE_SOURCE)
        for name, text in texts.items():
            with self.subTest(name):
                kept = validate_findings([blocking(text)])
                self.assertIn("[redacted]", kept[0]["text"], f"{MARK} the credential is found")
                self.assertFalse(half[:6] in kept[0]["text"], f"{MARK} no part of it is left")
                self.assertEqual(validate_findings(kept), kept, f"{MARK} the kept text is stable")
        saved = "".join(path.read_text() for path in self.state_path.rglob("*.json"))
        prompts = "".join(prompt for _, _, prompt in self.providers.prompts)
        self.assertFalse(half[:6] in output + saved + prompts, f"{MARK} no part is shown, saved or sent on")

    def test_ordinary_text_with_line_breaks_is_kept(self):
        for text in ("Bearer authentication\nis not checked", "The risk-\nbased check is missing", "See https" + "://host.invalid/a:b\nand c@d",
                     "Line one\n\n- point: a\n- point: b"):
            with self.subTest(text):
                self.assertEqual(validate_findings([note(text)]), [note(" ".join(text.split()))], f"{MARK} nothing is lost")

    def test_a_password_with_an_at_sign_is_redacted_whole(self):
        stored, _ = self.kept([note("At https" + "://user:" + "first" + "@" + "second" + "@host.invalid/x is logged")])
        self.assertEqual(stored, [note("At https://[redacted]host.invalid/x is logged")], f"{MARK} both parts are gone")

    def test_a_redaction_that_makes_the_text_longer_does_not_stop_a_resume(self):
        text = "https" + "://u:p@h.invalid " * 1 + "x" * (FINDING_ACCEPTED - 22)
        stored, _ = self.kept([note(text)])
        self.assertGreater(len(stored[0]["text"]), len(text) , f"{MARK} fixture: the placeholder is longer")
        self.assertEqual(validate_findings(stored), stored, f"{MARK} the kept text is accepted again")

    def test_a_credential_after_a_line_break_is_redacted_in_every_record(self):
        text = "Header Bearer\n" + secret() + " is logged"
        stored, output = self.kept([note(text)])
        self.assertEqual(stored, [note("Header Bearer [redacted] is logged")], f"{MARK} the meaning is kept")
        self.assertFalse(secret() in output + "".join(self.said), f"{MARK} the value is never shown")
        saved = [path.name for path in self.state_path.rglob("*.json") if secret() in path.read_text()]
        self.assertEqual(saved, [], f"{MARK} the value is in no saved answer, record or state")

    def test_a_security_defect_stays_blocking_after_the_repair(self):
        defect = {**DEFECT, "text": " Header\tlogged\nunmasked "}
        output, error = self.review_run({SECURITY: [("APPROVED", REPORT, [defect]), ("APPROVED", CLEAN, [])]}, "security")
        self.corrected_once(error, SECURITY_SOURCE)
        self.assertIn("- blocking (security): Header logged unmasked", output, f"{MARK} the flag decides")

    def test_the_approval_binds_the_kept_findings(self):
        self.kept([note("One\npoint")])
        bound = self.flow.approval_value("final")["final_findings"]
        self.flow.data["final_review"]["findings"] = [note("Another point")]
        self.assertNotEqual(self.flow.approval_value("final")["final_findings"], bound, f"{MARK} a change is noticed")

    def test_a_saved_answer_gives_the_same_findings_again(self):
        findings = [note(" a\nb "), blocking("Bearer\t" + secret() + " in log")]
        once = validate_findings(findings)
        self.assertEqual(validate_findings(once), once, f"{MARK} the repair changes a repaired finding no further")

    def test_defects_in_the_structure_are_still_refused(self):
        bad = {"not a list": {"text": "a", "severity": "note"}, "too many": [note("a")] * (FINDINGS_ACCEPTED + 1),
               "too long": [note("x" * (FINDING_ACCEPTED + 1))], "only white space": [note(" \n ")],
               "unknown severity": [{"text": "a", "severity": "Blocking"}], "severity with space": [{"text": "a", "severity": "note "}],
               "no severity": [{"text": "a"}], "extra key": [{**note("a"), "x": 1}], "text of another type": [note(["a"])],
               "direction override": [note("a‮b")], "zero width": [note("a​b")], "escape": [note("a\x1b[2Kb")],
               "surrogate": [note("a\ud800")], "only a credential": [note("Bearer " + secret()), note("sk-" + secret())],
               "flag without permission": [{**note("a"), "security": True}]}
        for name, value in bad.items():
            with self.subTest(name), self.assertRaises(Blocked):
                validate_findings(value)
        with self.assertRaises(Blocked):
            validate_findings([{**note("a"), "security": "true"}], True)


if __name__ == "__main__":
    unittest.main()
