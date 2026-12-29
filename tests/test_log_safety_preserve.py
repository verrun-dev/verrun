"""F001 preserve tests for saved-log masking, history redaction and native-log cleanup."""
import inspect
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import log_safety, workflow


def bearer():
    return "Bea" + "rer"


def secret(length=24):
    unit = "q7Z" + "k2V" + "w9X" + "b4T" + "n6R"
    return (unit * 6)[:length]


def api_key(length=16):
    return "s" + "k-" + secret(length)


class WorkflowExportsCharacterisationTest(unittest.TestCase):
    def test_expected_names_and_signatures_stay_on_workflow(self):
        names = (
            "LOG_DEPTH", "OMITTED", "WITHHELD", "QUOTED", "PARTLY", "ESCAPE", "ESCAPED",
            "GAP", "BREAK", "LINE", "broken_credential", "BROKEN", "BROKEN_URL",
            "WORD", "ORDINARY", "PORT", "broken_spans", "redact_saved", "redact_history",
            "unescape", "log_text", "saved_log", "read_regular", "clean_native_log",
        )
        for name in names:
            self.assertTrue(hasattr(workflow, name), f"workflow export missing: {name}")

        self.assertEqual(list(inspect.signature(workflow.redact_saved).parameters), ["text"])
        self.assertEqual(list(inspect.signature(workflow.redact_history).parameters), ["text"])
        self.assertEqual(list(inspect.signature(workflow.unescape).parameters), ["inner"])
        self.assertEqual(list(inspect.signature(workflow.saved_log).parameters), ["raw"])
        self.assertEqual(list(inspect.signature(workflow.read_regular).parameters), ["path"])
        self.assertEqual(list(inspect.signature(workflow.clean_native_log).parameters), ["path"])
        log_params = inspect.signature(workflow.log_text).parameters
        self.assertEqual(list(log_params), ["text", "clean"])
        self.assertIs(log_params["clean"].default, workflow.redact)


class SavedLogMaskingCharacterisationTest(unittest.TestCase):
    def test_nested_json_masks_escaped_value_and_retains_harmless_bytes(self):
        harmless = '{"type": "system", "path": "src\\/app.py", "text": "Plain \\"quoted\\"\\tcafé ☃"}'
        tok = secret(24)
        inner = json.dumps({"verdict": "APPROVED", "report": "auth " + bearer() + "\t" + tok})
        nested = json.dumps({"type": "result", "result": inner})
        masked_inner = json.dumps({"verdict": "APPROVED", "report": "auth " + bearer() + "\t[redacted]"})
        expected_nested = json.dumps({"type": "result", "result": masked_inner})

        saved = workflow.saved_log(harmless + "\n" + nested + "\n")
        expected = (harmless + "\n" + expected_nested + "\n").encode("utf-8")
        self.assertFalse(tok.encode("utf-8") in saved, "nested synthetic value must be masked")
        self.assertTrue(saved == expected, "harmless event and surrounding nested JSON bytes must stay intact")

    def test_over_depth_nesting_omits_inner_text_and_keeps_outer_event(self):
        tok = secret(24)
        deep = "auth " + bearer() + "\t" + tok
        for _ in range(6):
            deep = json.dumps(deep)
        raw = json.dumps({"type": "assistant", "text": deep}) + "\n"

        saved = workflow.saved_log(raw)
        self.assertFalse(tok.encode("utf-8") in saved, "over-depth synthetic value must not appear")
        self.assertIn(workflow.OMITTED.encode("utf-8"), saved)
        self.assertTrue(saved.startswith(b'{"type": "assistant", "text": '))
        self.assertNotEqual(saved, workflow.WITHHELD.encode("utf-8"))

    def test_malformed_escape_and_stray_quote_outcomes(self):
        tok = secret(24)
        bad_escape = '{"type": "assistant", "text": "bad \\q escape auth ' + bearer() + "\\t" + tok + '"}\n'
        expected_bad = (
            '{"type": "assistant", "text": "bad \\\\q escape auth ' + bearer() + '\\t[redacted]"}\n'
        ).encode("utf-8")
        saved_bad = workflow.saved_log(bad_escape)
        self.assertFalse(tok.encode("utf-8") in saved_bad, "invalid escape must not leak synthetic value")
        self.assertTrue(saved_bad == expected_bad, "invalid escape stretch is re-encoded with masked value")

        hidden_event = json.dumps({"type": "assistant", "text": "auth " + bearer() + "\t" + tok})
        for malformed in ('say "x ' + hidden_event + "\n", 'say "x ' + bad_escape):
            saved_stray = workflow.saved_log(malformed)
            self.assertFalse(tok.encode("utf-8") in saved_stray, "stray quote must not leak synthetic value")
            self.assertEqual(saved_stray, workflow.WITHHELD.encode("utf-8"))

    def test_escape_inside_value_cutoff_event_and_multiline_boundaries(self):
        head = api_key(16)
        tail = secret(14)[::-1]
        escaped_inside = '{"type": "assistant", "text": "use ' + head + "\\u0037" + tail + ' end"}\n'
        saved_inside = workflow.saved_log(escaped_inside)
        self.assertFalse(head[3:].encode("utf-8") in saved_inside or tail.encode("utf-8") in saved_inside,
                         "escaped interior character must not split masking")
        self.assertEqual(saved_inside, b'{"type": "assistant", "text": "use [redacted] end"}\n')

        saved_partial = workflow.saved_log('say "x ' + escaped_inside)
        self.assertFalse(tail.encode("utf-8") in saved_partial, "partial match tail must not leak")
        self.assertEqual(saved_partial, workflow.WITHHELD.encode("utf-8"))

        tok = secret(24)
        full_event = json.dumps({"type": "assistant", "text": "auth " + bearer() + "\t" + tok + " tail"})
        cutoff = full_event[:-2] + "\n"
        saved_cut = workflow.saved_log(cutoff)
        expected_cut = ('{"type": "assistant", "text": "auth ' + bearer() + "\\t[redacted] tail\n").encode("utf-8")
        self.assertFalse(tok.encode("utf-8") in saved_cut, "cutoff event must mask synthetic value")
        self.assertTrue(saved_cut == expected_cut, "cutoff event keeps unclosed text around masked value")

        below_threshold = "s" + "k-" + secret(5) + "\n" + secret(6) + "\n"
        self.assertTrue(workflow.saved_log(below_threshold) == below_threshold.encode("utf-8"),
                        "below-threshold broken value stays untouched")
        at_threshold = "s" + "k-" + secret(5) + "\n" + secret(7) + "\n"
        self.assertTrue(workflow.saved_log(at_threshold) == b"[redacted]\n", "mask at threshold")

        pw = secret(16)
        scheme = "https" + "://"
        account = "svc" + "user"
        url_text = scheme + account + ":" + pw[:8] + "\n" + pw[8:] + "@" + "internal.invalid/v1\n"
        saved_url = workflow.saved_log(url_text)
        self.assertFalse(pw[:8].encode("utf-8") in saved_url or pw[8:].encode("utf-8") in saved_url,
                         "broken URL secret must be masked")
        self.assertIn(b"internal.invalid/v1\n", saved_url)

        first_line = "Listening on http" + "://localhost:8080."
        second_line = "admin" + "@" + "internal.invalid"
        harmless_port = first_line + "\n" + second_line + "\n"
        self.assertEqual(workflow.saved_log(harmless_port), harmless_port.encode("utf-8"))

    def test_unicode_line_breaks_hide_split_values_in_history_and_json(self):
        for separator in ("\u0085", "\u2028", "\u2029"):
            public = "front" + separator + "back"
            self.assertEqual(workflow.redact_history(public), public)
            for gap in (separator, "\t" + separator + " ", json.dumps(separator)[1:-1]):
                for prefix in ("s" + "k-", bearer() + "\t"):
                    with self.subTest(separator=ascii(gap), bearer=prefix.startswith("B")):
                        value = prefix + secret(11) + gap + secret(13)
                        for encoded in (value, json.dumps({"message": value})):
                            for output in (workflow.redact_history(encoded), workflow.saved_log(encoded).decode()):
                                self.assertFalse(secret(10) in output, "part of a synthetic value was exposed")
                                self.assertIn("[redacted]", output)

    def test_encoding_failure_withholds_saved_log(self):
        self.assertEqual(workflow.saved_log("plain \ud800 text"), workflow.WITHHELD.encode("utf-8"))


class RuntimeLookupRedactionTest(unittest.TestCase):
    def test_patching_log_safety_log_text_to_raise_withholds_saved_log(self):
        with patch.object(log_safety, "log_text", side_effect=RecursionError("synthetic")) as mock_log_text:
            saved = workflow.saved_log("harmless log output\n")
        self.assertEqual(mock_log_text.call_count, 1)
        self.assertEqual(saved, workflow.WITHHELD.encode("utf-8"))

    def test_patching_log_safety_redact_saved_updates_saved_log_and_redact_history(self):
        sentinel = "CUSTOM_SENTINEL_MARKER"
        replacement = "[custom-masked]"

        def custom_redactor(text):
            return text.replace(sentinel, replacement)

        raw_event = json.dumps({"type": "assistant", "text": "line\t" + sentinel + " kept"}) + "\n"
        expected_event = (
            json.dumps({"type": "assistant", "text": "line\t" + replacement + " kept"}) + "\n"
        ).encode("utf-8")
        history_text = "Summary\n\tindented " + sentinel + "\u00a0detail\n    trailing"
        expected_history = "Summary\n\tindented " + replacement + "\u00a0detail\n    trailing"

        with patch.object(log_safety, "redact_saved", side_effect=custom_redactor):
            self.assertEqual(workflow.saved_log(raw_event), expected_event)
            self.assertEqual(workflow.redact_history(history_text), expected_history)

    def test_redact_history_masks_nonbreaking_space_value_while_preserving_whitespace(self):
        tok = secret(24)
        history = "First line\n\tindented\u00a0note " + bearer() + "\u00a0" + tok + "\n    second line"
        expected = "First line\n\tindented\u00a0note " + bearer() + "\u00a0[redacted]\n    second line"
        cleaned = workflow.redact_history(history)
        self.assertFalse(tok in cleaned, "nonbreaking-space value must be masked in history")
        self.assertTrue(cleaned == expected, "surrounding tabs, newlines and nonbreaking spaces must stay intact")

    def test_patching_log_safety_redact_saved_to_raise_withholds_log_and_propagates_in_history(self):
        failure = RuntimeError("synthetic redactor error")
        with patch.object(log_safety, "redact_saved", side_effect=failure):
            self.assertEqual(workflow.saved_log("any log text\n"), workflow.WITHHELD.encode("utf-8"))
            with self.assertRaises(RuntimeError) as caught:
                workflow.redact_history("any history text")
        self.assertIs(caught.exception, failure)


class NativeLogCleanupAndSafeFileTest(unittest.TestCase):
    def test_patching_log_safety_read_regular_to_refuse_regular_file_writes_withheld(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "antigravity.log"
            log_path.write_bytes(("raw " + api_key() + "\n").encode("utf-8"))
            with patch.object(log_safety, "read_regular", side_effect=PermissionError("denied")) as mock_reader:
                cleaned = workflow.clean_native_log(log_path)
            self.assertIs(cleaned, True)
            mock_reader.assert_called_once_with(log_path)
            self.assertTrue(log_path.read_bytes() == workflow.WITHHELD.encode("utf-8"),
                            "refused log must be replaced with the withheld marker")

    def test_patching_log_safety_saved_log_and_atomic_write_takes_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "antigravity.log"
            log_path.write_bytes(b"prefix \xff suffix\n")
            with patch.object(log_safety, "saved_log", return_value=b"[patched-saved-bytes]") as mock_saved:
                cleaned = workflow.clean_native_log(log_path)
            self.assertIs(cleaned, True)
            mock_saved.assert_called_once_with("prefix \ufffd suffix\n")
            self.assertEqual(log_path.read_bytes(), b"[patched-saved-bytes]")

            log_path.write_bytes(("key " + api_key() + "\n").encode("utf-8"))
            with patch.object(log_safety, "atomic_write") as mock_write:
                cleaned_again = workflow.clean_native_log(log_path)
            self.assertIs(cleaned_again, True)
            self.assertEqual(mock_write.call_count, 1)
            self.assertTrue(mock_write.call_args.args == (log_path, b"key [redacted]\n")
                            and not mock_write.call_args.kwargs, "only masked bytes may reach atomic_write")

    def test_write_failure_removes_raw_file_and_reports_unlink_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "antigravity.log"
            log_path.write_bytes(("key " + api_key() + "\n").encode("utf-8"))
            with patch.object(log_safety, "atomic_write", side_effect=OSError("disk full")):
                self.assertIs(workflow.clean_native_log(log_path), True)
            self.assertFalse(os.path.lexists(log_path))

            log_path.write_bytes(("key " + api_key() + "\n").encode("utf-8"))
            real_unlink = Path.unlink

            def refuse_log_unlink(candidate, *args, **kwargs):
                if candidate == log_path:
                    raise OSError("unlink refused")
                return real_unlink(candidate, *args, **kwargs)

            with patch.object(log_safety, "atomic_write", side_effect=OSError("disk full")), \
                    patch.object(Path, "unlink", refuse_log_unlink):
                self.assertIs(workflow.clean_native_log(log_path), False)
            self.assertTrue(log_path.is_file())

    def test_interruption_removes_raw_file_before_propagating(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "antigravity.log"
            log_path.write_bytes(("key " + api_key() + "\n").encode("utf-8"))
            with patch.object(log_safety, "saved_log", side_effect=KeyboardInterrupt("stop")):
                with self.assertRaises(KeyboardInterrupt):
                    workflow.clean_native_log(log_path)
            self.assertFalse(os.path.lexists(log_path))

    def test_missing_path_symlinks_and_directory_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.log"
            self.assertIs(workflow.clean_native_log(missing), True)
            self.assertFalse(os.path.lexists(missing))

            target = root / "target.txt"
            target_bytes = b"untouched owner file\x00\xff\n"
            target.write_bytes(target_bytes)
            link = root / "antigravity.log"
            link.symlink_to(target)
            with patch.object(log_safety, "read_regular") as mock_reader:
                self.assertIs(workflow.clean_native_log(link), True)
            mock_reader.assert_not_called()
            self.assertFalse(os.path.lexists(link))
            self.assertEqual(target.read_bytes(), target_bytes)

            dangling = root / "dangling.log"
            dangling.symlink_to(root / "never_created.txt")
            with patch.object(log_safety, "read_regular") as mock_reader:
                self.assertIs(workflow.clean_native_log(dangling), True)
            mock_reader.assert_not_called()
            self.assertFalse(os.path.lexists(dangling))

            folder = root / "folder.log"
            folder.mkdir()
            (folder / "inner.txt").write_bytes(("raw " + api_key() + "\n").encode("utf-8"))
            self.assertIs(workflow.clean_native_log(folder), True)
            self.assertTrue(folder.is_file())
            self.assertFalse(folder.is_dir())
            self.assertEqual(folder.read_bytes(), workflow.WITHHELD.encode("utf-8"))

    def test_read_regular_enforces_open_flags_regular_mode_and_descriptor_closure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            regular = root / "regular.log"
            payload = b"regular bytes\x00\xfe\n"
            regular.write_bytes(payload)
            folder = root / "subdir"
            folder.mkdir()
            link = root / "link.log"
            link.symlink_to(regular)

            opened_flags = []
            real_open = os.open

            def record_open(target, flags, *rest):
                opened_flags.append(flags)
                return real_open(target, flags, *rest)

            with patch.object(os, "open", side_effect=record_open):
                data = workflow.read_regular(regular)
            self.assertEqual(data, payload)
            self.assertEqual(opened_flags, [os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK])

            for rejected in (folder, link):
                with self.assertRaises((OSError, workflow.Blocked)):
                    workflow.read_regular(rejected)
            with patch.object(os, "fstat", return_value=Mock(st_mode=stat.S_IFIFO | 0o600)) as checked, \
                    patch.object(os, "close", wraps=os.close) as closed:
                with self.assertRaises(workflow.Blocked):
                    workflow.read_regular(regular)
            checked.assert_called_once()
            closed.assert_called_once_with(checked.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
