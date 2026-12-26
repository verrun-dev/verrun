"""F068: a stopped task ends with a STOPPED/SAFE/NEXT block, and its next step can succeed.

The real CLI runs in the synthetic Git repository of the other suites, with fake agents and gates: no model,
no Maven, no remote. Every reason, state and answer from Git here is synthetic.
"""
import contextlib
import inspect
import io
import json
import os
import re
import shlex
import unittest
from unittest.mock import patch

import test_auto_run as auto_run
import test_presentation as presentation
from verrun import main as app
from verrun import commit, views
from verrun.cli import cli
from verrun.core import Blocked
from verrun.providers import SignInRequired

MARK = "[F068 regression]"
CORRECTION = "Correction limit reached; inspect the evidence"
RED_RETRY = "RED assertion was not demonstrated after 2 test correction(s). Synthetic reason."
PLAN_REVISION = "Plan revision limit reached"
ORDINARY = "Synthetic stop"
SHA = "c0ffee1234"  # the commit the stub says holds the candidate: synthetic, never looked up
ANSI = re.compile(r"\x1b\[[0-9;]*m")
FIRST = ("STOPPED ", "YOUR DECISION ")
LABEL = re.compile(r"^(STOPPED|YOUR DECISION|SAFE|NEXT) +(\S.*)$")
ROW = re.compile(r"^  (\S+(?: \S+)*) {2,}(\S.*)$")
CONTINUED = re.compile(r"^ {3,}(\S.*)$")
# A fake terminal in CI shows no colour: these are cleared unless a test sets one itself.
CI_VARIABLES = ("CI", "CONTINUOUS_INTEGRATION", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "TF_BUILD",
                "JENKINS_URL", "TEAMCITY_VERSION")
INJECTED = ORDINARY + "\n\x1b[31mINJECTED"


class Tty(io.StringIO):
    """Standard output that says it is a terminal."""

    def isatty(self):
        return True


class StopBlock(auto_run.Consenting):
    def setUp(self):
        super().setUp()
        self.local(auto_run.BOTH)

    def stop(self, reason, *extra, at="final-review"):
        """An automatic run of a new task that stops with `reason` at the model call `at`. At the final review the
        candidate is saved and checked."""
        original = app.Workflow.check_delivery

        def check_delivery(flow, payload, report, binding, stage, *args, cached=False, **kwargs):
            if stage == at and not cached:
                raise Blocked(reason)
            return original(flow, payload, report, binding, stage, *args, cached=cached, **kwargs)

        with patch.object(app.Workflow, "check_delivery", check_delivery):
            code, output = self.cli(*auto_run.NEW, *extra)
        data = self.state()
        self.assertEqual("BLOCKED", data["stage"], f"the fixture task stopped: {output}")
        if at == "final-review":
            self.assertEqual("FINAL_REVIEW", data.get("resume_stage"),
                             f"the fixture task stopped at its final review: {output}")
            self.assertTrue(data["edits"], "the fixture task has a candidate")
        return code, output

    def save(self, data):
        self.state_file().write_text(json.dumps(data, indent=2))

    def without_candidate(self):
        data = self.state()
        data["edits"] = {}
        for key in ("verified_candidate", "exported_diff"):
            data.pop(key, None)
        self.save(data)

    def status(self, *extra, recorded=None):
        if recorded is None:
            return self.ok("status", "F001", *extra)
        with patch.object(commit, "recorded", side_effect=recorded):
            return self.ok("status", "F001", *extra)

    def tty(self, *argv, **env):
        """The command with standard output on a terminal; env sets or (with None) removes variables."""
        changed = {key: value for key, value in os.environ.items()
                   if key != "NO_COLOR" and key not in CI_VARIABLES}
        changed["TERM"] = "xterm-256color"
        for key, value in env.items():
            if value is None:
                changed.pop(key, None)
            else:
                changed[key] = value
        with patch.dict(os.environ, changed, clear=True), patch.object(presentation, "StringIO", Tty):
            code, output = self.cli(*argv)
        self.assertEqual(code, 0, output + self.err.getvalue())
        return output

    def next_of(self):
        return json.loads(self.status("--json"))["tasks"][0]["next"]

    def assertOneLine(self, text, marker, anchor):
        """No escape sequence anywhere in `text`, and `marker` only on a line that also holds `anchor`."""
        self.assertNotIn("\x1b", text, f"{MARK} no escape sequence anywhere in the output: {text!r}")
        lines = [line for line in text.splitlines() if marker in line]
        self.assertTrue(lines, f"the output shows the injected text: {text!r}")
        for line in lines:
            self.assertIn(anchor, line, f"{MARK} the injected text adds no line of its own: {line!r}")

    def continuing(self, output, flags):
        """An automatic run that stopped: the block ends it and resumes with `flags`, as its own Next row does."""
        _, labels = self.assertBlockLast(output, after="Automatic run stopped for you")
        expected = [f"{cli()} resume F001 {flags}"]
        self.assertEqual(expected, self.commands(labels), f"{MARK} the block keeps the run's flags: {output}")
        rows = self.next_row(output)
        self.assertTrue(rows, f"the run prints its Next row: {output}")
        self.assertEqual(expected, [line for line in rows[-1] if line.startswith(cli() + " ")],
                         f"{MARK} the block and the Next row give the same command: {output}")

    def next_row(self, text):
        found, last = [], None
        for line in text.splitlines():
            if (match := ROW.match(line)):
                last = (match.group(1), [match.group(2)])
                found.append(last)
            elif last is not None and (match := CONTINUED.match(line)):
                last[1].append(match.group(1))
            else:
                last = None
        return [lines for name, lines in found if name == "Next"]

    def block(self, output):
        """The last block of the output as (its lines, label: its values), colour taken out."""
        lines = [ANSI.sub("", line).rstrip() for line in output.splitlines()]
        starts = [index for index, line in enumerate(lines) if line.startswith(FIRST)]
        self.assertTrue(starts, f"{MARK} the output ends with a STOPPED or YOUR DECISION block: {output}")
        found = lines[starts[-1]:]
        labels, current = {}, None
        for line in found:
            if (match := LABEL.match(line)):
                current = match.group(1)
                labels[current] = [match.group(2)]
            elif current and line.strip():
                labels[current].append(line.strip())
        for label in ("SAFE", "NEXT"):
            self.assertIn(label, labels, f"{MARK} the block has a {label} row: {output}")
        return found, labels

    def commands(self, labels):
        """The commands of NEXT. The one with an N the owner must replace is introduced by the word Type."""
        lines = [line.removeprefix("Type ") for line in labels["NEXT"]]
        return [line for line in lines if line.startswith(cli() + " ")]

    def sentences(self, labels, label):
        return " ".join(line for line in labels[label] 
                        if not line.removeprefix("Type ").startswith(cli() + " "))

    def assertBlockLast(self, output, after=None):
        """Exactly one block, after the line `after`, and the last line printed is one of its NEXT commands."""
        lines = [ANSI.sub("", line).rstrip() for line in output.splitlines()]
        starts = [index for index, line in enumerate(lines) if line.startswith(FIRST)]
        self.assertEqual(1, len(starts), f"{MARK} exactly one stop block: {output}")
        start = starts[0]
        safe = next((index for index in range(start, len(lines)) if lines[index].startswith("SAFE ")), None)
        self.assertIsNotNone(safe, f"{MARK} SAFE follows STOPPED: {output}")
        following = next((index for index in range(safe, len(lines)) if lines[index].startswith("NEXT ")), None)
        self.assertIsNotNone(following, f"{MARK} NEXT follows SAFE: {output}")
        last = [line for line in lines if line.strip()][-1]
        self.assertTrue(last.startswith(" ") and last.strip().removeprefix("Type ").startswith(cli() + " "),
                        f"{MARK} the last line printed is a NEXT command: {last!r}")
        if after is not None:
            at = max((index for index, line in enumerate(lines) if after in line), default=None)
            self.assertIsNotNone(at, f"the output says {after!r}: {output}")
            self.assertLess(at, start, f"{MARK} the block comes after {after!r}: {output}")
        return self.block(output)


class CorrectionLimitTest(StopBlock):
    def expected(self):
        return [f"{cli()} diff F001", f"{cli()} close F001 --delivered-by-hand", f"{cli()} cancel F001"]

    def exhaust(self):
        """An automatic run whose every final review asks for changes, until the correction limit stops it."""
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = original(role, model, prompt, cwd, schema)
            if result.data["stage"] == "final-review":
                result.data["verdict"] = "CHANGES_REQUIRED"
            return result

        self.providers.invoke = invoke
        code, output = self.cli(*auto_run.NEW, "--max-calls", "20")
        self.assertEqual("BLOCKED", self.state()["stage"], f"the fixture task stopped: {output}")
        self.assertEqual(2, self.stages().count("correct"), f"both review corrections were used: {output}")
        self.assertIn(f"Automatic run stopped for you: {CORRECTION}", output, "stopped by the correction limit")
        return code, output

    def test_the_run_that_reaches_the_limit_ends_with_the_block(self):
        code, output = self.exhaust()
        self.assertEqual(code, app.STOPPED, output)
        found, labels = self.assertBlockLast(output, after="Automatic run stopped for you")
        self.assertIn(f"F001 · {CORRECTION}", found[0], f"{MARK} STOPPED names the task and the reason: {found[0]}")
        expected = self.expected()
        expected.insert(1, f"{cli()} resume F001")
        self.assertEqual(expected, self.commands(labels), f"{MARK} offer one owner-approved review round: {output}")
        self.assertIn("one extra correction", self.next_of()["text"])
        self.ok("diff", "F001")

    def test_status_ends_with_stopped_safe_and_next_and_offers_no_resume(self):
        self.stop(CORRECTION)
        output = self.status()
        found, labels = self.assertBlockLast(output)
        self.assertTrue(found[0].startswith("STOPPED "), f"{MARK} the first word is STOPPED: {found[0]}")
        self.assertIn(f"F001 · {CORRECTION}", found[0], f"{MARK} STOPPED names the task and the reason")
        self.assertEqual(self.expected(), self.commands(labels), f"{MARK} diff, close and cancel: {output}")
        self.assertNotIn("resume", "\n".join(found), f"{MARK} the block suggests no resume: {output}")

    def test_the_next_row_and_json_say_a_resume_gives_no_new_correction(self):
        self.stop(CORRECTION)
        following = self.next_of()
        self.assertEqual(self.expected(), following["commands"], f"{MARK} --json next: {following}")
        self.assertIn("no new correction", following["text"], f"{MARK} the text says why: {following}")
        self.assertNotIn("resume", json.dumps(following), f"{MARK} --json next has no resume: {following}")
        text = self.status()
        self.assertEqual([[following["text"], *following["commands"]]], self.next_row(text),
                         f"{MARK} the Next row says the same as --json: {text}")

    def test_diff_and_close_by_hand_are_accepted_in_that_state(self):
        self.stop(CORRECTION)
        commands = self.next_of()["commands"]
        self.assertEqual(self.expected(), commands, f"{MARK} the offered commands: {commands}")
        for command in commands[:2]:
            with self.subTest(command=command):
                self.ok(*shlex.split(command)[1:])
        data = self.state()
        self.assertEqual("CANCELLED", data["stage"], "closed by hand")
        self.assertIsInstance(data.get("delivered_by_hand"), dict, "recorded as delivered by hand")

    def test_cancel_is_accepted_in_that_state(self):
        self.stop(CORRECTION)
        commands = self.next_of()["commands"]
        self.assertEqual(self.expected(), commands, f"{MARK} the offered commands: {commands}")
        self.ok(*shlex.split(commands[2])[1:])
        self.assertEqual("CANCELLED", self.state()["stage"], "cancelled")


class OtherLimitsTest(StopBlock):
    def assertNoResume(self, first):
        following = self.next_of()
        commands = following["commands"]
        self.assertNotIn("resume", json.dumps(following), f"{MARK} no resume after this limit: {following}")
        self.assertEqual(first, commands[:1], f"{MARK} the first command looks at the task: {commands}")
        self.assertEqual([f"{cli()} close F001 --delivered-by-hand", f"{cli()} cancel F001"], commands[1:],
                         f"{MARK} then close by hand or cancel: {commands}")
        _, labels = self.assertBlockLast(self.status())
        self.assertEqual(commands, self.commands(labels), f"{MARK} the block gives the same commands")

    def test_the_red_retry_limit_offers_no_resume(self):
        self.stop(RED_RETRY)
        self.assertNoResume([f"{cli()} diff F001"])

    def test_the_plan_revision_limit_offers_no_resume(self):
        self.stop(PLAN_REVISION)
        self.assertNoResume([f"{cli()} diff F001"])

    def test_without_a_candidate_or_a_plan_show_is_offered(self):
        self.stop(PLAN_REVISION)
        self.without_candidate()
        self.assertFalse(self.state().get("plan"), "the fixture task has no saved plan")
        self.assertNoResume([f"{cli()} show F001"])
        self.ok("show", "F001")

    def test_with_a_saved_plan_and_no_candidate_show_plan_is_offered(self):
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.stop(PLAN_REVISION, at="tests")
        self.without_candidate()
        self.assertTrue(self.state().get("plan"), "the fixture task has a saved plan")
        self.assertNoResume([f"{cli()} show F001 --plan"])
        self.ok("show", "F001", "--plan")

    def test_an_ordinary_stop_keeps_todays_next(self):
        self.stop(ORDINARY)
        self.assertEqual({"text": "Fix what stopped it, then continue from the saved checkpoint.",
                          "commands": [f"{cli()} resume F001"]}, self.next_of(), "every other stop keeps resume")


class SafeTest(StopBlock):
    def safe(self, **options):
        _, labels = self.block(self.status(**options))
        return self.sentences(labels, "SAFE")

    def test_safe_says_only_what_the_saved_state_shows(self):
        self.stop(CORRECTION)
        safe = self.safe()
        for sentence in ("The candidate and the evidence are saved.", "Its last checks passed.",
                         "Nothing was committed."):
            self.assertIn(sentence, safe, f"{MARK} SAFE: {safe}")
        safe = self.safe(recorded=lambda root, digest: (SHA, ["verrun/F001"]))
        self.assertIn(f"Committed as {SHA}", safe, f"{MARK} SAFE names the commit: {safe}")
        self.assertNotIn("Nothing was committed.", safe, f"{MARK} a commit was made: {safe}")
        safe = self.safe(recorded=OSError("synthetic: Git cannot be read"))
        self.assertNotIn("Nothing was committed.", safe, f"{MARK} Git unknown says nothing of a commit: {safe}")
        self.assertNotIn("Committed as", safe, f"{MARK} Git unknown says nothing of a commit: {safe}")
        data = self.state()
        data.pop("verified_candidate", None)
        self.save(data)
        safe = self.safe()
        self.assertIn("The candidate and the evidence are saved.", safe, f"{MARK} SAFE: {safe}")
        self.assertNotIn("Its last checks passed.", safe, f"{MARK} not verified: {safe}")
        self.without_candidate()
        safe = self.safe()
        self.assertIn("No candidate is saved yet.", safe, f"{MARK} no candidate: {safe}")
        self.assertNotIn("The candidate and the evidence are saved.", safe, f"{MARK} no candidate: {safe}")


class ModelCallLimitTest(StopBlock):
    def limited(self):
        auto_run.SignInDuringATaskTest.signed_out_at(self, "claude")
        self.auto(*auto_run.NEW)
        del self.providers.ready
        self.providers.seen.clear()
        code, output = self.cli("resume", "F001", "--auto", "--max-calls", "3")
        self.assertEqual((code, self.state()["stage"]), (app.STOPPED, "PAUSED"), output)
        return output

    def assertLimitBlock(self, output, needed, used=3):
        _, labels = self.block(output)
        self.assertEqual([f"{cli()} resume F001 --auto --max-calls N"], self.commands(labels),
                         f"{MARK} resume with N left to the owner: {output}")
        text = self.sentences(labels, "NEXT")
        self.assertIn(f"N is the most calls the task may use in all. It has used {used}.", text, f"{MARK} {text}")
        if needed is None:
            self.assertNotIn("It needs", text, f"{MARK} no count when the calls are unknown: {text}")
        else:
            self.assertIn(f"It needs {needed} more.", text, f"{MARK} the calls the task waits for: {text}")
        self.assertNotRegex("\n".join(labels["NEXT"]), r"--max-calls \d", f"{MARK} no number is suggested")

    def test_budget_next_is_shared_by_json_and_terminal(self):
        self.limited()
        info = json.loads(self.status("--json"))["tasks"][0]
        self.assertEqual((info["status_version"], info["stop_code"]), (1, "call_limit"))
        _, labels = self.block(self.status())
        self.assertEqual(info["next"]["commands"], self.commands(labels))
        self.assertIn(info["next"]["text"], self.sentences(labels, "NEXT"))

    def test_setup_before_resume_preserves_the_limit_and_only_labels_the_placeholder(self):
        self.limited()
        self.local("[verrun]\nsubscription_confirmed = false\nclaude_authorized = true\n")
        before = self.state()
        info = json.loads(self.status("--json"))["tasks"][0]
        self.assertEqual(info["stop_code"], "call_limit")
        self.assertIs(info["next"]["requires_limit"], True)
        setup, resume = f"{cli()} setup", f"{cli()} resume F001 --auto --max-calls N"
        self.assertEqual(info["next"]["commands"], [setup, resume])
        output = self.status()
        _, labels = self.block(output)
        for lines in (labels["NEXT"], self.next_row(output)[-1]):
            self.assertEqual(lines[-2:], [setup, "Type " + resume])
        self.assertEqual(self.state(), before)

    def test_the_resume_that_reaches_the_limit_ends_with_the_block(self):
        output = self.limited()
        self.assertIn("To continue, run the command above with a higher --max-calls than 3.", output,
                      "limit_reached stays word for word")
        self.assertBlockLast(output, after="Automatic run stopped for you")
        self.assertLimitBlock(output, 1)

    def test_status_keeps_the_next_row_and_the_block_gives_the_limit(self):
        self.limited()
        following = self.next_of()
        self.assertTrue(any("resume F001" in command for command in following["commands"]),
                        f"the Next row stays as today: {following}")
        output = self.status()
        self.assertBlockLast(output)
        self.assertLimitBlock(output, 1)

    def test_the_calls_needed_count_the_final_review_after_a_correction(self):
        self.limited()
        data = self.state()
        data["resume_stage"], data["corrections"] = "IMPLEMENTATION", 1
        self.save(data)
        self.assertLimitBlock(self.status(), 2)

    def test_a_correction_the_limit_has_no_room_for_gives_the_same_next_step(self):
        self.fail_the_first_build()
        code, output = self.cli(*auto_run.NEW, "--max-calls", "4")
        self.assertEqual((code, self.state()["stage"]), (app.STOPPED, "PAUSED"), output)
        self.assertIn("Waiting for your yes to 1 model call", output, "the fixture stopped on an extra call")
        self.assertBlockLast(output)
        self.assertLimitBlock(output, 2)  # the correction and the final review after it
        self.assertLimitBlock(self.status(), 2)
        self.assertIn("the extra model calls are waiting for you", output, f"{MARK} the row Approve: {output}")

    def test_an_extra_call_within_the_limit_keeps_the_ordinary_next_step(self):
        self.fail_the_first_build()
        self.cli(*auto_run.NEW, "--max-calls", "4")
        data = self.state()
        data["autonomy"]["limit"] = 9
        self.save(data)
        _, labels = self.block(self.status())
        self.assertNotIn("N is the most calls", self.sentences(labels, "NEXT"), f"{MARK} room is left: {labels}")

    def test_unknown_calls_give_no_count(self):
        self.limited()
        with patch.object(views, "roles_for", return_value=[]):
            output = self.status()
        self.assertLimitBlock(output, None)

    def assertCallsNeeded(self, output, used, needed):
        """The block names the calls used, and the calls still needed either rightly or not at all."""
        _, labels = self.block(output)
        self.assertEqual([f"{cli()} resume F001 --auto --max-calls N"], self.commands(labels),
                         f"{MARK} resume with N left to the owner: {output}")
        text = self.sentences(labels, "NEXT")
        self.assertIn(f"N is the most calls the task may use in all. It has used {used}.", text, f"{MARK} {text}")
        self.assertIn(re.findall(r"It needs (\d+) more", text), ([], [str(needed)]),
                      f"{MARK} the outstanding calls are counted from the saved evidence or left out: {text}")

    def test_a_pending_security_final_review_counts_both_final_reviews(self):
        self.providers.detail.update(risk="security", pipeline="standard")

        def ready(model, cwd):
            if model["provider"] == "claude" and "implement" in self.stages():
                raise SignInRequired("claude")
        self.providers.ready = ready
        self.auto(*auto_run.NEW)
        data = self.state()
        self.assertEqual(("BLOCKED", "FINAL_REVIEW"), (data["stage"], data.get("resume_stage")),
                         "the fixture task stopped before its final reviews")
        self.assertFalse(data.get("security_final_review"), "the security final review is still to come")
        del self.providers.ready
        used = len(data["runs"])
        code, output = self.cli("resume", "F001", "--auto", "--max-calls", str(used))
        self.assertEqual((code, self.state()["stage"]), (app.STOPPED, "PAUSED"), output)
        self.assertIn("[VERRUN] Model call limit reached", output, "the limit stopped the resume")
        self.assertCallsNeeded(output, used, 2)
        self.assertCallsNeeded(self.status(), used, 2)

    def test_saved_plan_reviews_are_not_counted_as_calls_needed(self):
        auto_run.SavedReviewTest.reviewed_then_stopped(self, "architect")
        data = self.state()
        data["model_calls"]["started"]["review"] = 1
        self.save(data)
        code, output = self.cli("resume", "F001", "--auto", "--max-calls", "4")
        self.assertEqual((code, self.state()["stage"]), (app.STOPPED, "PAUSED"), output)
        self.assertIn("[VERRUN] Model call limit reached", output, "the limit stopped the resume")
        self.assertCallsNeeded(output, 4, 1)
        self.assertCallsNeeded(self.status(), 4, 1)


class WhereItShowsTest(StopBlock):
    def test_an_interrupted_run_ends_with_the_block(self):
        self.refined()
        self.ok("approve", "F001")
        with patch.object(app.Workflow, "advance", side_effect=KeyboardInterrupt):
            code, output = self.cli("run", "F001")
        self.assertEqual((code, self.state()["stage"]), (130, "PAUSED"), output)
        found, _ = self.assertBlockLast(output, after="Interrupted by owner")
        self.assertTrue(found[0].startswith("STOPPED "), f"{MARK} {found[0]}")

    def test_a_task_waiting_for_its_scope_ends_with_your_decision(self):
        self.refined()
        found, _ = self.assertBlockLast(self.status())
        self.assertTrue(found[0].startswith("YOUR DECISION "), f"{MARK} the first word: {found[0]}")
        self.assertIn("F001", found[0], f"{MARK} it names the task: {found[0]}")

    def test_run_all_ends_with_one_block_after_batch_stopped(self):
        self.refined()
        code, output = self.cli("run-all")
        self.assertNotEqual(code, 0, output)
        self.assertBlockLast(output, after="Batch stopped at F001")

    def test_a_completed_task_shows_no_block(self):
        code, output = self.cli(*auto_run.NEW)
        self.assertEqual((code, self.state()["stage"]), (0, "COMPLETED"), output)
        for text in (output, self.status()):
            self.assertFalse([line for line in text.splitlines() if line.startswith(FIRST)], text)

    def test_a_cancelled_task_shows_no_block(self):
        self.refined()
        output = self.ok("cancel", "F001")
        for text in (output, self.status()):
            self.assertFalse([line for line in text.splitlines() if line.startswith(FIRST)], text)

    def test_a_task_delivered_by_hand_shows_no_block(self):
        self.refined()
        output = self.ok("close", "F001", "--delivered-by-hand")
        for text in (output, self.status()):
            self.assertFalse([line for line in text.splitlines() if line.startswith(FIRST)], text)

    def test_a_reason_cannot_add_a_line_or_an_escape_sequence(self):
        self.stop(ORDINARY + "\n\x1b[31mINJECTED")
        output = self.status()
        raw = output.splitlines()
        starts = [index for index, line in enumerate(raw) if line.startswith("STOPPED ")]
        self.assertTrue(starts, f"{MARK} a block is shown: {output!r}")
        first = raw[starts[-1]]
        self.assertIn(ORDINARY, first, f"{MARK} the reason is on the STOPPED line: {first!r}")
        self.assertIn("INJECTED", first, f"{MARK} on one line: {first!r}")
        self.assertNotIn("\x1b", "\n".join(raw[starts[-1]:]), f"{MARK} no escape sequence in the block")

    def test_an_injected_reason_stays_on_its_line_in_the_whole_output(self):
        _, output = self.stop(INJECTED)
        self.assertOneLine(output + self.err.getvalue(), "INJECTED", ORDINARY)
        self.assertOneLine(self.status(), "INJECTED", ORDINARY)

    def test_an_injected_title_stays_on_its_line_in_status(self):
        self.stop(ORDINARY)
        data = self.state()
        data["refinement"]["title"] = "Synthetic title\n\x1b[31mINJECTEDTITLE"
        self.save(data)
        self.assertOneLine(self.status(), "INJECTEDTITLE", "Synthetic title")

    def test_a_resume_stopped_for_the_claude_consent_ends_with_the_block(self):
        self.local("[verrun]\nsubscription_confirmed = true\n")
        self.refined()
        self.providers.failures.append(("final-review", "claude", "quota"))
        self.auto("run", "F001", "--auto", "--authorize-claude")
        data = self.state()
        self.assertEqual(("BLOCKED", "FINAL_REVIEW"), (data["stage"], data.get("resume_stage")),
                         "the fixture task stopped at its final review")
        self.providers.seen.clear()
        code, output = self.cli("resume", "F001", "--auto", "--max-calls", "6")
        self.assertEqual((code, self.state()["stage"]), (app.STOPPED, "FINAL_REVIEW"), output)
        found, labels = self.assertBlockLast(output, after="No model call was started.")
        self.assertRegex(found[0], r"^STOPPED +F001 · ", f"{MARK} STOPPED names the task: {found[0]}")
        self.assertIn("Claude is configured for code_reviewer", found[0], f"{MARK} and the setup reason: {found[0]}")
        self.assertEqual([f"{cli()} setup", f"{cli()} resume F001 --auto --max-calls 6"], self.commands(labels),
                         f"{MARK} the setup stop's own next steps: {output}")

    def test_an_ordinary_automatic_stop_resumes_with_auto(self):
        _, output = self.stop(ORDINARY)
        self.continuing(output, "--auto")

    def test_an_ordinary_automatic_stop_keeps_the_typed_limit(self):
        _, output = self.stop(ORDINARY, "--max-calls", "20")
        self.continuing(output, "--auto --max-calls 20")

    def test_a_literal_n_for_max_calls_is_still_refused_by_the_parser(self):
        for argv in (("new", "Synthetic request", "--auto", "--max-calls", "N"),
                     ("run", "F001", "--auto", "--max-calls", "N"),
                     ("resume", "F001", "--auto", "--max-calls", "N")):
            with self.subTest(argv=argv):
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
                    app.build_parser().parse_args(list(argv))
                self.assertEqual(2, raised.exception.code, f"argparse refuses N as before: {errors.getvalue()}")
                self.assertIn("argument --max-calls: invalid int value: 'N'", errors.getvalue(),
                              "the same message as before")


class ColourTest(StopBlock):
    def test_piped_no_color_and_dumb_output_have_no_escape_sequence(self):
        self.stop(CORRECTION)
        for name, output in (("pipe", self.status()), ("NO_COLOR", self.tty("status", "F001", NO_COLOR="1")),
                             ("TERM=dumb", self.tty("status", "F001", TERM="dumb")),
                             ("CI", self.tty("status", "F001", CI="true"))):
            with self.subTest(output=name):
                self.block(output)
                self.assertNotIn("\x1b", output, f"{MARK} no escape sequence: {output!r}")

    def test_a_terminal_shows_the_labels_in_colour(self):
        self.stop(CORRECTION)
        output = self.tty("status", "F001")
        self.assertIn("\x1b[1m\x1b[31mSTOPPED", output, f"{MARK} STOPPED in bold red: {output!r}")
        self.assertIn("\x1b[1mSAFE", output, f"{MARK} SAFE in bold: {output!r}")
        found = re.search(r"((?:\x1b\[[0-9;]*m)+)NEXT", output)
        self.assertIsNotNone(found, f"{MARK} NEXT in colour: {output!r}")
        self.assertIn("\x1b[1m\x1b[31mStopped", output, f"{MARK} the Stopped label as STOPPED: {output!r}")
        self.assertIn(found.group(1) + "Next", output, f"{MARK} the Next label as NEXT: {output!r}")
        self.assertNotIn("\x1b[31m" + CORRECTION, output, f"{MARK} the reason keeps the terminal's colour")

    def test_a_paused_task_shows_stopped_in_bold_yellow(self):
        self.refined()
        self.ok("approve", "F001")
        with patch.object(app.Workflow, "advance", side_effect=KeyboardInterrupt):
            self.cli("run", "F001")
        self.assertEqual("PAUSED", self.state()["stage"], "the fixture task is paused")
        output = self.tty("status", "F001")
        self.assertIn("\x1b[1m\x1b[33mSTOPPED", output, f"{MARK} STOPPED in bold yellow: {output!r}")
        self.assertIn("\x1b[1m\x1b[33mStopped", output, f"{MARK} the Stopped label alike: {output!r}")

    def test_the_default_status_text_is_unchanged_and_the_block_follows_it(self):
        self.stop(CORRECTION)
        with patch.object(views, "status_text", wraps=views.status_text) as spy:
            output = self.status()
        args = spy.call_args.args
        plain = views.status_text(*args)
        self.assertTrue(output.startswith(plain + "\n"), f"today's status text comes first: {output}")
        self.assertIn("colour", inspect.signature(views.status_text).parameters, f"{MARK} status_text takes colour")
        self.assertEqual(plain, views.status_text(*args, colour=False), f"{MARK} colour=False is today's text")
        rest = output[len(plain):]
        self.assertTrue(any(line.startswith("STOPPED ") for line in rest.splitlines()),
                        f"{MARK} the block follows the status text: {rest}")


if __name__ == "__main__":
    unittest.main()
