"""F029: saved provider logs never hold a credential, also not one that a JSON escape hides from the raw scan.

The real Workflow.invoke runs with the scripted stand-in providers of test_review_findings (the fake providers of
test_verrun): no model, network or CLI is used. Credential-shaped values are built from parts at runtime and are never
put in an assertion message, so the checks use assertTrue/assertFalse with fixed messages.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_review_findings
import test_verrun
from verrun.rules import validate_findings
from verrun.workflow import log_text

MARK = "[F029 regression]"
GUARD = "[F029]"
LOGS = ("stdout.log", "stderr.log", "antigravity.log")


def bearer():
    return "Bea" + "rer"


def token():
    return "q" * 12 + "Z" * 12


def key():
    return "s" + "k-" + "x" * 16


def event(text, kind="assistant"):
    """One JSON event line as a provider prints it: control characters and quotes are JSON-escaped."""
    return json.dumps({"type": kind, "text": text})


class LoggingProviders(test_review_findings.ScriptedProviders):
    """The scripted stand-ins; every call prints the configured output and writes the configured antigravity.log."""

    def __init__(self):
        super().__init__()
        self.stdout = self.stderr = self.native = ""
        self.extra = {}

    def invoke(self, role, model, prompt, cwd, schema):
        result = super().invoke(role, model, prompt, cwd, schema)
        result.data.update(copy.deepcopy(self.extra.get((result.data["stage"], role), {})))
        result.process = test_verrun.answered(self.stdout, self.stderr)
        (cwd.parent / "antigravity.log").write_bytes(self.native.encode("utf-8"))
        return result


class LogRedactionFixture(test_review_findings.ReviewFindingsFixture):
    def setUp(self):
        super().setUp()
        self.providers = LoggingProviders()

    def output(self, text):
        """The same text on stdout, on stderr and in antigravity.log."""
        self.providers.stdout = self.providers.stderr = self.providers.native = text

    def refine(self):
        """Runs the one refine call. Returns the type name of what it raised, or None; a message could quote output."""
        with redirect_stdout(StringIO()):
            try:
                self.flow.refine()
            except Exception as error:
                return type(error).__name__
        return None

    def saved_logs(self):
        runs = [path.parent for path in sorted(self.state_path.glob("*/result.json"))]
        self.assertTrue(runs, f"{GUARD} the run recorded a model call")
        logs = []
        for run in runs:
            for name in LOGS:
                path = run / name
                self.assertTrue(path.is_file(), f"{GUARD} {run.name}/{name} is saved")
                logs.append((f"{run.name}/{name}", path.read_bytes()))
        return logs

    def assert_absent(self, values, mark):
        for name, data in self.saved_logs():
            for value in values:
                self.assertFalse(value.encode() in data, f"{mark} {name} holds no synthetic credential")

    def assert_masked(self, text, values, mark=MARK):
        self.output(text)
        error = self.refine()
        self.assertIsNone(error, f"{mark} the call saves its logs without raising (raised {error})")
        self.assert_absent(values, mark)


class RawCredentialTest(LogRedactionFixture):
    """Values the raw scan already finds stay masked."""

    def test_one_space_after_the_bearer_label_is_masked(self):
        self.assert_masked(event("auth " + bearer() + " " + token()) + "\n", [token()], GUARD)

    def test_several_spaces_after_the_bearer_label_are_masked(self):
        self.assert_masked(event("auth " + bearer() + "    " + token()) + "\n", [token()], GUARD)

    def test_a_key_after_a_real_space_is_masked(self):
        self.assert_masked(event("key " + key()) + "\n", [key()], GUARD)


class EscapedCredentialTest(LogRedactionFixture):
    """Values a JSON escape hides from the raw scan."""

    def test_a_json_escaped_tab_after_the_bearer_label_is_masked(self):
        self.assert_masked(event("auth " + bearer() + "\t" + token()) + "\n", [token()])

    def test_a_json_escaped_space_after_the_bearer_label_is_masked(self):
        line = '{"type": "assistant", "text": "auth ' + bearer() + "\\u0020" + token() + '"}'
        self.assert_masked(line + "\n", [token()])

    def test_a_key_right_after_an_escaped_line_break_is_masked(self):
        self.assert_masked(event("line one\n" + key()) + "\n", [key()])

    def test_a_key_whose_first_letter_is_escaped_is_masked(self):
        rest = key()[1:]
        line = '{"type": "assistant", "text": "key ' + "\\u0073" + rest + '"}'
        self.assert_masked(line + "\n", [rest])

    def test_an_answer_nested_as_escaped_json_in_an_event_is_masked(self):
        answer = json.dumps({"verdict": "APPROVED", "report": "auth " + bearer() + "\t" + token()})
        line = json.dumps({"type": "result", "result": answer})
        self.assert_masked(event("started", "system") + "\n" + line + "\n", [token()])
        for name, data in self.saved_logs():
            self.assertTrue(b"APPROVED" in data and event("started", "system").encode() in data,
                            f"{GUARD} {name} keeps the answer around the value")

    def test_only_the_stretch_that_held_a_credential_is_rewritten(self):
        clean = event('Plain "quoted" text\twith a tab and café')
        hidden = event("auth " + bearer() + "\t" + token())
        masked = '{"type": "assistant", "text": "auth ' + bearer() + '\\t[redacted]"}'
        self.output(clean + "\n" + hidden + "\n")
        error = self.refine()
        self.assertIsNone(error, f"{GUARD} the call saves its logs without raising (raised {error})")
        expected = (clean + "\n" + masked + "\n").encode()
        for name, data in self.saved_logs():
            self.assertTrue(data == expected,
                            f"{MARK} {name}: the clean event is kept byte for byte and only the hidden value is masked")

    def test_text_nested_deeper_than_the_limit_holds_no_credential(self):
        value = "auth " + bearer() + "\t" + token()
        for _ in range(6):
            value = json.dumps(value)
        self.assert_masked(event(value) + "\n", [token()])


class FailOpenTest(LogRedactionFixture):
    """Malformed output around an escape-hidden credential cannot let it through to a log."""

    def hidden(self):
        return event("auth " + bearer() + "\t" + token())

    def test_an_unbalanced_quote_before_the_credential(self):
        text = 'note "open\n' + 'say "x ' + self.hidden() + "\n"
        self.assert_masked(text, [token()])

    def test_an_unbalanced_quote_before_a_depth_two_nested_answer(self):
        answer = json.dumps({"verdict": "APPROVED", "report": "auth " + bearer() + "\t" + token()})
        line = json.dumps({"type": "result", "result": answer})
        self.assert_masked('say "x ' + line + "\n", [token()])

    def test_an_unbalanced_quote_before_an_event_nesting_the_answer_two_levels_deep(self):
        value = json.dumps(json.dumps("auth " + bearer() + "\t" + token()))
        self.assert_masked('say "x ' + event(value) + "\n", [token()])

    def test_an_invalid_escape_in_the_same_stretch(self):
        line = '{"type": "assistant", "text": "bad \\q escape auth ' + bearer() + "\\t" + token() + '"}'
        self.assert_masked(line + "\n", [token()])

    def test_a_real_line_break_inside_the_stretch(self):
        line = '{"type": "assistant", "text": "first\nsecond auth ' + bearer() + "\\t" + token() + '"}'
        self.assert_masked(line + "\n", [token()])

    def test_a_lone_surrogate_escape_next_to_the_credential(self):
        line = '{"type": "assistant", "text": "\\ud800 auth ' + bearer() + "\\t" + token() + '"}'
        self.assert_masked(line + "\n", [token()])


class EscapeInsideTheValueTest(LogRedactionFixture):
    """A credential whose own characters are escaped is masked whole, not up to the first escape."""

    def test_an_escape_inside_a_long_value(self):
        rest = "w" * 17
        for name, value in {"slash": bearer() + " " + token() + "\\/" + rest, "digit": key() + "\\u0037" + rest,
                            "letter": bearer() + "\\t" + token() + "\\u0041" + rest}.items():
            for before in ("", 'say "x '):
                with self.subTest(value=name, stray_quote=bool(before)):
                    self.setUp()
                    self.assert_masked(before + '{"type": "assistant", "text": "auth ' + value + ' end"}\n',
                                       [token(), key(), rest])
                    for log, data in self.saved_logs() if not before else ():
                        self.assertTrue(b" end" in data, f"{GUARD} {log} keeps the text around the value")


class SavedLogTest(LogRedactionFixture):
    def test_a_redaction_that_fails_withholds_all_three_logs(self):
        self.output(event("auth " + bearer() + "\t" + token()) + "\n")
        with patch("verrun.log_safety.log_text", side_effect=RecursionError("synthetic")):
            error = self.refine()
        self.assertIsNone(error, f"{GUARD} the task goes on (raised {type(error).__name__})")
        for name, data in self.saved_logs():
            self.assertEqual(data, b"[log withheld: redaction failed]", f"{GUARD} {name} holds nothing of the output")


class CutOffOutputTest(LogRedactionFixture):
    """A provider that is stopped in the middle of an event leaves a quote that is never closed."""

    def test_a_credential_in_an_event_that_was_cut_off_is_masked_and_the_rest_is_kept(self):
        whole = event("auth " + bearer() + "\t" + token() + " and more text")
        text = event("first") + "\n" + whole[:-2] + "\n" + event("last") + "\n"
        self.assert_masked(text, [token()])
        for name, data in self.saved_logs():
            kept = data.decode()
            self.assertTrue(event("first") in kept and event("last") in kept and "and more text\n" in kept,
                            f"{GUARD} {name} keeps everything else")

    def test_a_long_event_that_was_cut_off_takes_no_time(self):
        # 200 kB took 40 seconds, and four times as much for twice the length.
        cut = event('val x = "some text" // line\n' * 7000)[:-2]
        began = time.monotonic()
        self.assertTrue(log_text(cut) == cut, f"{GUARD} harmless output stays as it is")
        self.assertLess(time.monotonic() - began, 10, f"{GUARD} the time grows with the length, not with its square")


class HarmlessOutputTest(LogRedactionFixture):
    def test_harmless_output_is_saved_byte_for_byte_in_all_three_logs(self):
        nested = json.dumps({"verdict": "APPROVED", "report": "Line one\nLine two \\ back \"q\""})
        text = "\n".join([
            event('Plain line with a "quote" and a tab\there', "system"),
            event("Café ☃ snow"),
            json.dumps({"type": "assistant", "text": "Café ☃"}, ensure_ascii=False),
            json.dumps({"type": "result", "result": nested}),
            event("auth " + bearer() + "\tshort"),
            'plain text with "a quoted stretch" and no escapes',
            '{"path": "src\\/main\\/A.kt", "text": "Café \\u2603"}',  # escapes another writer would choose
            ""])
        self.output(text)
        error = self.refine()
        self.assertIsNone(error, f"{GUARD} the call saves its logs without raising (raised {error})")
        for name, data in self.saved_logs():
            self.assertEqual(data, text.encode("utf-8"), f"{GUARD} {name} keeps harmless output byte for byte")


class ReviewLogTest(LogRedactionFixture):
    def test_validated_review_findings_stay_in_result_json_and_no_log_holds_the_value(self):
        raw = [{"text": "Consider a guard for the empty list.", "severity": "note"},
               {"text": "Header auth " + bearer() + " " + token() + " is logged.", "severity": "note"}]
        expected = validate_findings(copy.deepcopy(raw))
        self.providers.extra = {("final-review", "code_reviewer"): {"findings": raw}}
        self.providers.script = {("final-review", "code_reviewer"): [("APPROVED", "Final report.\n")]}
        self.output(event("auth " + bearer() + "\t" + token()) + "\n")
        _, error = self.final_review()
        self.assertIsNone(error, f"{GUARD} the approved final review does not stop the task")
        records = [json.loads(path.read_text())
                   for path in self.state_path.glob("final-review-code_reviewer-*/result.json")]
        self.assertEqual(len(records), 1, f"{GUARD} one code review run")
        self.assertEqual(records[0].get("findings"), expected, f"{GUARD} result.json keeps the validated findings")
        self.assertFalse(token() in json.dumps(records[0]), f"{GUARD} result.json holds no synthetic credential")
        self.assert_absent([token()], MARK)

    def test_a_credential_only_in_the_decoded_answer_reaches_no_log(self):
        report = "Review notes.\nauth " + bearer() + " " + token() + "\n"
        self.providers.script = {("review", "tester"): [("APPROVED", report)]}
        self.output(event("working", "system") + "\n")
        _, error = self.plan_review()
        self.assertIsNone(error, f"{GUARD} the approved plan review does not stop the task")
        self.assert_absent([token()], GUARD)


if __name__ == "__main__":
    unittest.main()
