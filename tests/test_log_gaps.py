"""F037: a credential that real line breaks run through, a provider log that cannot be read, and control characters in
the name of a failed test.

The real Workflow.invoke runs with the scripted stand-in providers of test_log_redaction: no model, network or CLI is
used. Credential-shaped values are built from parts at runtime and are never put in an assertion message.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from random import Random
from string import ascii_letters, ascii_lowercase, digits
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_log_redaction import LogRedactionFixture, bearer, event
import test_red_in_green
import test_resilience
import test_verrun
from verrun import log_safety, workflow
from verrun.providers import ProcessFailure, redact
from verrun.workflow import failure_text, log_text

MARK = "[F037 regression]"
# Looked up by name, so that the tests of behaviour that stays also run on code without it.
redact_saved = getattr(workflow, "redact_saved", redact)
BREAKS = {"LF": "\n", "CRLF": "\r\n", "CR": "\r", "indent": "\n    ", "tab": "\n\t", "wide indent": "\n" + " " * 16,
          "space before": " \t\n", "two": "\n\n", "two CRLF": "\r\n\r\n", "blank line": "\n   \n\t"}


def secret(length=24):
    """Characters of a random-looking value: no part of it is a word or a number."""
    return ("q7Zk2Vw9Xb4Tn6Rm" * 9)[:length]


def forms(gap):
    """Each kind of credential with gap inside it, as (name, text, parts that must be gone)."""
    value = secret()
    halves = value[:11], value[11:]
    for name, label in (("key", "s" + "k-"), ("token key", "gh" + "p_"), ("cloud key", "AI" + "za"), ("jwt", "ey" + "J"),
                        ("bearer", bearer() + " ")):
        yield f"{name}, in the value", label + halves[0] + gap + halves[1], halves
        for place in range(1, len(label.rstrip())):
            yield f"{name}, in the label at {place}", label[:place] + gap + label[place:] + value, (value,)
        yield f"{name}, after the label", label.rstrip() + gap + value, (value,)
        yield f"{name}, twice", label + value[:8] + gap + value[8:16] + gap + value[16:], (value[:8], value[8:16], value[16:])
    user, password = "deploy" + "user", secret(14)
    address = "https" + "://"
    for place in (1, 2):
        yield f"address, in the scheme at {place}", f"https{'://'[:place]}{gap}{'://'[place:]}{user}:{password}@h", (password,)
    for mark in ":@([{<'`>)}]$!":
        yield f"address, {mark} in the password", f"{address}{user}:pa{mark}{password[:7]}{gap}{password[7:]}@h", (password[:7], password[7:])
    for name, text in (("password", f"{user}:{password[:7]}{gap}{password[7:]}@"), ("user", f"{user[:5]}{gap}{user[5:]}:{password}@"),
                       ("scheme", f"{gap}{user}:{password}@"), ("colon", f"{user}{gap}:{gap}{password}@"),
                       ("at sign", f"{user}:{password}{gap}@")):
        yield f"address, at the {name}", address + text + "host.invalid/path", (password[:7], password[7:])


class WrappedCredentialTest(LogRedactionFixture):
    def gone(self, text, parts, name):
        for part in parts:
            self.assertFalse(part in text, f"{MARK} a part is left: {name}")

    def test_no_form_survives_any_line_break(self):
        for kind, gap in BREAKS.items():
            for name, text, parts in forms(gap):
                for before, after in (("", ""), ("see ", "\n"), ('"', '"'), ("(", ")."), ("", ", then"), ("> ", "\n\n# next")):
                    saved = redact_saved(before + text + after)
                    self.gone(saved, parts, f"{name}, {kind}, before {after!r}")
                    self.assertTrue(saved.endswith(after), f"{MARK} the text after it stays: {name}, {kind}")

    def test_every_saved_file_is_clean_for_raw_text_and_for_json_events(self):
        pieces, text = [], ""
        for name, broken, parts in forms("\n  "):
            text += f"{name} {broken} end\n"
            pieces += parts
        answer = test_verrun.FakeProviders.invoke

        def report(providers, *call):
            result = answer(providers, *call)
            result.data["report"] += "\n" + text
            return result

        for output in (text, event(text) + "\n", json.dumps({"result": event(text)}) + "\n"):
            with self.subTest(kind=output[:8]), patch.object(test_verrun.FakeProviders, "invoke", report):
                self.setUp()
                self.assert_masked(output, pieces, MARK)
                reports = list(self.state_path.glob("*/report.md"))
                self.assertEqual(len(reports), 1, "fixture: the report is saved")
                self.gone(reports[0].read_text(), pieces, "report.md")
                self.assertIn("token key, in the value [redacted] end", reports[0].read_text(), f"{MARK} the rest is kept")

    def test_a_value_of_many_lines_is_gone_to_the_last_one(self):
        lines = [secret(144)[start:start + 12] for start in range(0, 144, 12)] * 8
        for gap in ("\n", "\r\n    "):
            self.assertEqual(redact_saved("a " + bearer() + " " + gap.join(lines) + " b"), "a " + bearer() + " [redacted] b",
                             f"{MARK} ninety-six lines")

    def test_a_part_that_looks_like_a_word_hides_no_later_part(self):
        for label in (bearer() + " ", "s" + "k-"):
            for first in (secret(24), secret(5)):
                saved = redact_saved(label + first + "\ndeadbeef\n2026\n" + secret(17) + "\nabcdef {")
                self.gone(saved, (first, "deadbeef", "2026", secret(17), "abcdef"), "a word in the middle")

    def test_a_credential_after_a_credential_is_found(self):
        broken = secret(11) + "\n" + secret(16)
        for first in (bearer() + " " + broken, "s" + "k-" + broken, bearer() + " " + secret()):
            for label in (bearer() + " ", "Bea\nrer "):
                for value in (broken, secret()):
                    self.gone(redact_saved(first + "\n" + label + value + " end"), (secret(11), secret(16)), "the second one")

    def test_random_values_in_any_width_are_gone(self):
        random = Random(37)
        for alphabet in (ascii_letters + digits, ascii_lowercase + digits, "0123456789abcdef", ascii_lowercase + "234567"):
            left = 0
            for _ in range(2000):
                value, width = "".join(random.choice(alphabet) for _ in range(48)), random.randrange(4, 40)
                first = random.randrange(width)
                parts = [value[:first], *(value[at:at + width] for at in range(first, 48, width))]
                left += redact_saved("s" + "k-" + "\n".join(filter(None, parts))) != "[redacted]"
            self.assertLess(left, 10, f"{MARK} only a last part that looks like a word can stay")

    def test_a_value_inside_a_shorter_or_other_one_is_found(self):
        key = "s" + "k-" + secret(8) + "\n" + secret(16)
        self.gone(redact_saved(bearer() + "\n" + key), (secret(8), secret(16)), "a key after a bare label")
        inner = "s" + "k-ey" + "Jq7Zk2Vw9." + secret(9) + "\n" + secret(16)
        self.gone(redact_saved(inner), (secret(9), secret(16)), "a token with a dot inside a key")

        self.gone(redact_saved(" ".join([bearer(), bearer(), secret(9) + "\n" + secret(16)])), (secret(9), secret(16)),
                  "a label after a label")

    def test_a_value_is_found_at_every_depth_and_after_a_stray_quote(self):
        for first in (secret(11), secret(21)):
            self.found_at_every_depth("auth " + bearer() + " " + first + "\n" + secret(14)[::-1], (first, secret(14)[::-1]))

    def found_at_every_depth(self, value, parts):
        for depth in range(7):
            self.gone(redact_saved(event(value)), parts, f"{depth} levels, quoted in a report")
            for before in ("", 'say "x '):
                text = before + event(value)
                saved = log_text(text, redact_saved) if redact_saved is not redact else log_text(text)
                self.gone(saved, parts, f"{depth} levels, stray quote {bool(before)}")
                if not before:
                    self.assertTrue(saved.startswith('{"type": "assistant"'), f"{MARK} {depth} levels: the event is kept")
            value = json.dumps(value)

    def test_a_credential_on_one_line_is_masked_as_redact_does(self):
        for label in ("s" + "k-", "ey" + "J", bearer() + " "):
            for after in ("", "-", "-.", "\n", "\n\nnext"):
                text = "a " + label + secret() + after
                self.assertEqual(redact_saved(text), redact(text))

    def test_the_next_line_of_ordinary_text_stays_after_a_whole_credential(self):
        whole = bearer() + " " + secret()
        for following in ("Content-Type: application/json", "2026-12-16 08:00:00 started", "src/app.py changed", "Done", "",
                          "    at work", "HTTP/1.1 200", "{}"):
            self.assertEqual(redact_saved(whole + "\n" + following), bearer() + " [redacted]\n" + following,
                             f"{MARK} only the credential goes")

    def test_an_address_right_after_another_one_is_found(self):
        user, password = "deploy" + "user", secret(14)
        broken = f"https://{user}:{password[:7]}\n{password[7:]}@h.invalid"
        for before in ("http://localhost:8080\n", "http://a.invalid:80\nhttp://b.invalid:81\n", "http://db:x\n", "https://example.invalid\n",
                       f"https://u:{secret(9)}@h\n", broken.replace(password[:7], secret(6)) + "\n", "http://localhost:8080\ndb=",
                       "http://localhost:8080,"):
            self.gone(redact_saved(before + broken), (password[:7], password[7:]), "the second address")
        ported = "https:\n//" + user + ":" + secret(9) + "@h.invalid:8080\nnext"
        self.gone(redact_saved(ported), (secret(9),), "a port after the host of a broken address")
        after_escape = "x\\ns" + "k-" + secret(8) + "\n" + secret(16)
        self.gone(redact_saved(after_escape), (secret(8), secret(16)), "a label right after an escaped break")
        for start in (f"https://{user}:7\n", f"https://{user[:4]}\n{user[4:]}:4711.\n"):
            self.gone(redact_saved(start + secret(12) + "@h.invalid"), (secret(12),), "digits that are no port")
        numbers = "https:\n//" + user + ":4711@h.invalid"
        self.assertNotIn("4711", redact_saved(numbers), f"{MARK} a password of digits on the line of its user")

    def test_ordinary_lines_after_a_whole_credential_stay(self):
        paths = "\n".join(f"src/main/kotlin/no/app/orderService{number}.kt" for number in range(300))
        for whole in (bearer() + " " + secret(), "s" + "k-" + secret()):
            saved = redact_saved(whole + "\n" + paths + "\nend of list")
            self.assertTrue(saved.endswith("[redacted]\n" + paths + "\nend of list"), f"{MARK} the list of files stays")
            odd = redact_saved(whole + "\n" + secret(13) + "\n" + paths)
            self.gone(odd, (secret(13),), "a part before ordinary lines")
            self.assertTrue(odd.endswith(paths.split("\n", 1)[1]), f"{MARK} and the lines after it stay")
            three = redact_saved(whole + "\n" + secret(13) + "\none\ntwo\nthree")
            self.assertTrue(three.endswith("[redacted]\none\ntwo\nthree"), f"{MARK} three ordinary lines are no end of a value")
            self.gone(redact_saved(whole + "\n" + secret(13) + "\none\ntwo"), ("one", "two"), "two lines can be its end")
            self.gone(redact_saved(whole + "\nqZKvWXbTn"), ("qZKvWXbTn",), "letters in no order of a name")

    def test_text_without_a_credential_is_saved_byte_for_byte(self):
        words = bearer() + "\ntoken\nshould\nnever\nappear\nin\nhere"
        for text in (words, bearer() + "\nabc", "s" + "k-\nshort", "ey" + "J\nshort", "task-\nforce-of-many-people-here",
                     "open http://localhost:8080/\nuser: a@b.invalid", event("http://a.invalid") + "\n" + event("k:v a@b"),
                     "Traceback:\n    at one\n\tat two\r\n\r\n  end\r", "ro-RO\nsk-SK\nsl-SI\nsq-AL\nsr-Latn-RS\nsv-SE\n",
                     "It uses " + bearer() + " authentication\nmiddleware.\n", "- " + bearer() + "\n  authentication/authorization\n",
                     "registry http://localhost:4873\n@scope/pkg@1.0.0\n", "at http://my.host:8080\nok\nok\nbob@h.invalid\n",
                     "Listening on http://localhost:8080.\nadmin@h.invalid\n", "(http://localhost:8080)\nadmin@h.invalid\n",
                     "http://db:5432\nadmin@h.invalid\n", "http://my.host:8080:\n@scope/pkg\n", "ssh://host:22\ngit@h.invalid:x\n",
                     "http://[::1]:8080\nbob@h.invalid\n", "default:\n//x\nname:\n@Override\n", "* http://localhost:3000\n\n\n@scope/pkg\n"):
            self.assertEqual(redact_saved(text), text)
            self.assertEqual(log_text(text, redact_saved) if redact_saved is not redact else log_text(text), log_text(text))

    def test_a_broken_value_counts_from_the_same_length_as_a_whole_one(self):
        for label, least in (("s" + "k-", 12), ("gh" + "p_", 12), ("AI" + "za", 12), ("ey" + "J", 22), (bearer() + " ", 20)):
            for length, masked in ((least - 1, False), (least, True)):
                value = secret(length)
                self.assertEqual(redact(label + value) != label + value, masked, "fixture: the length that counts")
                text = label + value[:5] + "\n" + value[5:]
                self.assertEqual(redact_saved(text) != text, masked, f"{MARK} {length} characters")

    def test_an_escaped_label_after_a_stray_quote_hides_no_broken_value(self):
        for line in ('"text": "auth \\u0042' + bearer()[1:] + " " + secret(11) + "\\n" + secret(16) + '"',
                     '"text": "\\u0073k-' + secret(11) + "\\n" + secret(16) + '"'):
            for before in ("", 'say "x '):
                saved = log_text(before + line, redact_saved) if redact_saved is not redact else log_text(before + line)
                self.gone(saved, (secret(11), secret(16)), f"stray quote {bool(before)}")

    def test_the_checks_that_refuse_an_edit_are_as_before(self):
        text = "s" + "k-" + secret(8) + "\n" + secret(8)
        self.assertEqual(redact(text), text, "redact reads one line at a time")

    def test_large_and_hostile_output_takes_one_pass(self):
        size = 300_000
        label, scheme = bearer(), "://"
        inputs = {"blanks before a value": label + " " * size + secret(), "escaped tabs": label + "\\t" * (size // 2) + secret(),
                  "backslashes before a value": label + "\\" * size + "t" + secret(), "blanks in an event": event(label + " " * size + secret()),
                  "blanks and breaks": (label + " " * 1000 + secret() + "\n") * (size // 1030), "addresses in a row": "://a\n" * (size // 5),
                  "colons and blanks": (":" + " " * 500) * (size // 501), "words in a row": "s" + "k-" + "aB" * (size // 2) + "\n!",
                  "keys in ordinary lines": ("s" + "k-abcd-efgh-ijkl\n") * (size // 18), "blank after a part": label + " a" + " " * size,
                  "labels in ordinary lines": (label + "\nword\n") * (size // 12), "passwords": scheme + ("a:a@\n" * (size // 5)),
                  "backslashes": label + "\\" * size, "escaped breaks": label + "\\n" * (size // 2), "letters": "s\n" * (size // 2),
                  "ordinary": "ordinary output of a build, line by line\n" * (size // 41),
                  "labels": (label + "  ") * (size // 8), "labels on lines": (label + "\n") * (size // 7),
                  "addresses": scheme * (size // 3), "addresses on lines": (scheme + "a\n") * (size // 5),
                  "colons": scheme + "a:" * (size // 2), "prefixes in one run": ("s" + "k-") * (size // 3) + "!",
                  "tokens in one run": ("ey" + "J.") * (size // 4) + "!", "broken run": (secret(60) + "\n") * (size // 61),
                  "long key": "s" + "k-" + secret(60) * (size // 60), "blank": label + " " * size,
                  "blank lines": (label + "\n" + " " * 40) * (size // 47), "dashes": "s" + "k-" + "\n" + "-" * size,
                  "short keys": ("s" + "k-" + secret(12) + "\nword\n") * (size // 21)}
        for name, text in inputs.items():
            started = time.monotonic()
            redact_saved(text)
            self.assertLess(time.monotonic() - started, 3, f"{MARK} linear time: {name}")


class NativeLogTest(LogRedactionFixture):
    LOG = "antigravity.log"

    def setUp(self):
        super().setUp()
        self.raw = "s" + "k-" + secret()
        self.output("key " + self.raw + "\n")
        self.error = None
        answer = self.providers.invoke

        def invoke(*call):
            result = answer(*call)
            self.folder = call[3].parent
            self.prepare(self.folder / self.LOG)
            if self.error:
                raise self.error
            return result

        self.providers.invoke = invoke
        self.prepare = lambda path: None

    def only_the_log(self, name, owner, failure):
        """Patch owner.name so that it fails for the provider's own log, and works for every other file."""
        original = getattr(owner, name)

        def call(first, *rest, **named):
            if Path(first).name == self.LOG:
                raise failure
            return original(first, *rest, **named)
        return patch.object(owner, name, call)

    def recorded(self):
        record = json.loads((self.folder / "result.json").read_text())
        self.assertFalse(record.get("unfinished"), f"{MARK} the result of the call is recorded")
        self.assertEqual([path.name for path in self.folder.iterdir() if path.is_dir()], [], f"{MARK} the snapshot is gone")
        for path in self.folder.iterdir():
            self.assertFalse(self.raw.encode() in path.read_bytes(), f"{MARK} no raw credential is left")
        return record

    def test_a_log_that_cannot_be_read_is_withheld_and_the_call_counts_as_it_ended(self):
        for error in (None, ProcessFailure("timeout", "refiner")):
            with self.subTest(error=bool(error)):
                self.setUp()
                self.error = error
                self.prepare = lambda path: path.chmod(0)
                with self.only_the_log("read_bytes", Path, PermissionError("no")), \
                        self.only_the_log("open", os, PermissionError("no")):
                    raised = self.refine()
                self.assertEqual(raised, type(error).__name__ if error else None, f"{MARK} the outcome of the call is kept")
                record = self.recorded()
                self.assertEqual("failure" in record, bool(error))
                self.assertEqual((self.folder / self.LOG).read_text(), workflow.WITHHELD, f"{MARK} the log is withheld")

    def test_a_link_is_removed_and_its_target_left_alone(self):
        target = self.root / "outside.txt"
        for text in ("the owner's file", None):
            with self.subTest(target=bool(text)):
                self.setUp()
                target = self.root / "outside.txt"
                if text:
                    target.write_text(text)

                def link(path):
                    path.unlink()
                    path.symlink_to(target)
                self.prepare = link
                self.assertIsNone(self.refine())
                self.assertFalse(os.path.lexists(self.folder / self.LOG), f"{MARK} the link is gone")
                self.recorded()
                self.assertEqual(target.read_text() if text else target.exists(), text or False)

    def test_a_pipe_never_holds_the_run(self):
        def pipe(path):
            path.unlink()
            os.mkfifo(path)
        self.prepare = pipe
        self.assertIsNone(self.refine())
        self.assertTrue((self.folder / self.LOG).is_file(), f"{MARK} the pipe is gone")  # reading one would wait forever
        self.assertEqual((self.folder / self.LOG).read_text(), workflow.WITHHELD, f"{MARK} a pipe is replaced unread")
        self.recorded()

    def test_a_folder_in_the_place_of_the_log_is_removed(self):
        def folder(path):
            path.rename(path.with_name("moved"))
            path.mkdir()
            path.with_name("moved").rename(path / "inner.log")
        self.prepare = folder
        self.assertIsNone(self.refine(), f"{MARK} the call goes on")
        self.assertTrue((self.folder / self.LOG).is_file(), f"{MARK} the folder is gone")
        self.recorded()

    def test_reading_leaves_no_file_open_and_follows_no_link(self):
        reader = getattr(workflow, "read_regular", None)
        self.assertIsNotNone(reader, f"{MARK} a guarded reader")
        (self.root / "folder").mkdir()
        (self.root / "file").write_text("text")
        (self.root / "link").symlink_to(self.root / "file")
        before = os.dup(0)
        os.close(before)
        for name in ("folder", "link"):
            for _ in range(5):
                with self.assertRaises((OSError, workflow.Blocked)):
                    reader(self.root / name)
        self.assertEqual(reader(self.root / "file"), b"text")
        after = os.dup(0)
        os.close(after)
        self.assertEqual(before, after, f"{MARK} every descriptor is closed")

    def test_an_interruption_while_the_log_is_cleaned_leaves_no_raw_log(self):
        with patch.object(log_safety, "saved_log", side_effect=lambda raw: self.interrupted(raw)):
            with self.assertRaises(KeyboardInterrupt):
                self.flow.refine()
        self.assertFalse((self.folder / self.LOG).exists(), f"{MARK} the raw log is gone")
        self.recorded()

    def interrupted(self, raw):
        if self.calls == 2:  # stdout and stderr are saved first
            raise KeyboardInterrupt
        self.calls += 1
        return b"saved"

    calls = 0

    def test_a_raw_log_is_named_also_when_the_snapshot_cannot_be_deleted(self):
        original = workflow.shutil.rmtree

        def fails(path, *rest, **named):
            original(path, *rest, **named)
            raise PermissionError("no")
        with self.only_the_log("atomic_write", log_safety, OSError("full")), self.only_the_log("unlink", Path, OSError("no")), \
                patch.object(workflow.shutil, "rmtree", fails):
            with self.assertRaises(Exception) as raised:
                self.flow.refine()
        self.assertIn("Delete ", str(raised.exception), f"{MARK} the owner is told")

    def test_a_log_that_cannot_be_replaced_is_removed(self):
        with self.only_the_log("atomic_write", log_safety, OSError("full")):
            self.assertIsNone(self.refine(), f"{MARK} the call goes on")
        self.assertFalse((self.folder / self.LOG).exists(), f"{MARK} no raw log stays")
        self.recorded()

    def test_a_raw_log_that_stays_stops_the_task_and_is_named(self):
        for error in (None, ProcessFailure("timeout", "refiner")):
            with self.subTest(error=bool(error)):
                self.setUp()
                self.error = error
                with self.only_the_log("atomic_write", log_safety, OSError("full")), \
                        self.only_the_log("unlink", Path, OSError("no")):
                    try:
                        self.flow.refine()
                        stopped = None
                    except Exception as raised:
                        stopped = raised
                self.assertIsInstance(stopped, workflow.Blocked, f"{MARK} the task stops")
                named = (self.folder / self.LOG).relative_to(self.root).as_posix()
                self.assertIn(f"Delete {named} yourself", str(stopped), f"{MARK} the owner is told which file")
                record = json.loads((self.folder / "result.json").read_text())
                self.assertFalse(record.get("unfinished"), f"{MARK} the result is recorded first")
                self.assertEqual("failure" in record, bool(error), f"{MARK} with the error of the call")
                self.assertEqual([path for path in self.folder.iterdir() if path.is_dir()], [], f"{MARK} and no snapshot")


class FailureTextTest(unittest.TestCase):
    def test_a_name_or_message_controls_no_terminal(self):
        hostile = "a\x1b[2J\x07\x00\x7f\r‮b​\x9b"
        item = {"suite": "S" + hostile, "test": "t" + hostile, "kind": "k" + hostile, "type": "T" + hostile,
                "message": "m" + hostile + "\n\tmore"}
        shown = failure_text(item)
        self.assertEqual("".join(c for c in shown if not c.isprintable()), "\n\t", f"{MARK} only the message keeps breaks")
        self.assertTrue(shown.endswith("b??\n\tmore"), f"{MARK} and the text around them stays")
        self.assertEqual(failure_text({"test": "1\u00a0000", "message": "1\u202f000"}), "1\u00a0000 (failure unknown type): 1\u202f000")
        self.assertEqual(failure_text({"suite": "a\nb", "test": "c\td", "type": "e\nf"}), "a?b · c?d (failure e?f): ", MARK)

    def shown_when(self, module, case, test, run):
        """What the terminal shows in a run of another test's fixture."""
        fixture = getattr(module, case)(test)
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            run(fixture)
        return "".join(c for c in out.getvalue() if not c.isprintable() and c not in "\n\t")

    def test_a_failing_test_the_writer_blames_controls_no_terminal(self):
        name = "redaction\x9b2J\u202e\r"

        def run(fixture):
            fixture.developer_report = f"The test {name} compares two objects and not their text.\n"
            record = {**test_resilience.GREEN_FAILURE, "failure_details": [{**test_resilience.FAILED_TEST, "test": name}]}
            flow = fixture.approved([[record]])
            flow.advance()
            self.assertEqual(fixture.providers.count("tests"), 2, "fixture: the tests go back")
        self.assertEqual(self.shown_when(test_resilience, "GreenFailureRouteTest",
                                         "test_the_developer_points_at_a_failing_test_and_the_test_writer_corrects_it", run), "", MARK)

    def test_a_red_test_missing_in_green_controls_no_terminal(self):
        def run(fixture):
            fixture.registered()
            fixture.red_with([test_red_in_green.IDENTITY])
            fixture.green_with(first=[{"gate": "RED-IN-GREEN", "passed": False, "expected": 1, "absent": ["a\x9b2J\u202e\rb"]}])
            print(*fixture.cli("run", "F001"), fixture.err.getvalue())
            self.assertEqual(fixture.state()["stage"], "BLOCKED", "fixture: the stop names the test")
        self.assertEqual(self.shown_when(test_red_in_green, "WorkflowTest",
                                         "test_a_red_test_missing_in_green_stops_for_the_owner_without_a_correction", run), "", MARK)

    def test_an_ordinary_failure_reads_as_before(self):
        self.assertEqual(failure_text({"test": "t"}), "t (failure unknown type): ")
        self.assertEqual(failure_text({"suite": None, "test": "t", "type": None, "message": "æ · 1"}), "t (failure unknown type): æ · 1")
        self.assertEqual(failure_text({"suite": "s", "test": "s", "kind": "error", "type": "E", "message": "a\n\tb"}),
                         "s (error E): a\n\tb")


if __name__ == "__main__":
    unittest.main()
