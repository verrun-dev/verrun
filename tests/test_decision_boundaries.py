"""The decisions an automatic approval, a stopped task and a reused suggestion rest on, as callers see them.

Written against the entries that existed before the decisions had modules of their own (Auto.refusal,
approval_boundary, views.following, views.stop_code, Workflow.suggested_refinement), so every test here also
passes on the code as it was. No model, no terminal and no network: the task is a stand-in with only what is read.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main, scope_mentions, suggest, views, workflow
from verrun.core import Blocked, sha
from verrun.intake import HEADINGS

CHANGED = "the source, the specification or the Verrun rules changed since the last approval"
LARGE = "Large scope · 16 files. Consider splitting the task before approving more than 15 files"
LINES = "the specification changes existing test lines, which a person approves"
UNTESTED = "the task changes production code and names no test file, so no test would show the change"
UNCOMMITTED = "no local commit can be made of the candidate, so a person decides what happens to it"


def pending(**refinement):
    """A task as an automatic approval reads it: one test file and one production file, nothing to report."""
    detail = {"risk": "low", "verification": "red", "test_files": ["tests/test_a.py"],
              "implementation_files": ["src/a.py"], **refinement}
    flow = Mock()
    flow.task = {"id": "F001", "kind": "bug"}
    flow.data = {"stage": "REFINED", "refinement": detail, "approvals": {}}
    flow.cfg = {"file_rules": SimpleNamespace(
        category=lambda path: "test" if path.startswith("tests/") else "production")}
    flow.scope_warning.return_value = None
    flow.test_updates.return_value = []
    flow.planned_calls.return_value = []
    flow.calls_made.return_value = 0
    flow.security_review.return_value = False
    flow.planned.return_value = False
    return flow


class AutomaticRefusal(unittest.TestCase):
    def test_every_reason_has_its_place_and_the_first_one_is_given(self):
        flow = pending(risk="deep", test_files=[])
        flow.scope_warning.return_value = LARGE
        flow.test_updates.return_value = [{"path": "tests/test_b.py"}]
        flow.calls_made.return_value = 5
        auto, batch = main.Auto("run --auto", limit=6), [{}, {}]
        outside = patch.object(scope_mentions, "contradictions", return_value=["LICENSE", "setup.cfg"])
        with outside:
            self.assertEqual(auto.refusal(flow, "new source baseline", batch, None), CHANGED)
            self.assertEqual(auto.refusal(flow, "baseline", batch, None), LARGE)
            auto.person = True  # the owner sits there: the warning is put to them and stops nothing
            self.assertEqual(auto.refusal(flow, "baseline", batch, None),
                             "the task's risk is deep, which a person approves")
            flow.data["refinement"]["risk"] = "low"
            self.assertEqual(auto.refusal(flow, "baseline", batch, None), LINES)
            self.assertEqual(auto.refusal(flow, "baseline", batch, None, lines=True),
                             "`LICENSE`, `setup.cfg` are named by the specification but not in the scope, "
                             "and no task may change them under [classification]")
        with patch.object(scope_mentions, "contradictions", return_value=["LICENSE"]):
            self.assertEqual(auto.refusal(flow, "baseline", batch, None, lines=True),
                             "`LICENSE` is named by the specification but not in the scope, "
                             "and no task may change it under [classification]")
        self.assertEqual(auto.refusal(flow, "baseline", batch, None, lines=True), UNTESTED)
        over = "the task would use 7 model calls, more than the 6 this command allows (--max-calls)"
        with outside:  # asked: the owner answers, and only the call limit still stops the run
            self.assertEqual(auto.refusal(flow, "baseline", batch, None, asked=True), over)
        flow.data["refinement"]["test_files"] = ["tests/test_a.py"]
        self.assertEqual(auto.refusal(flow, "baseline", batch, None, lines=True), over)
        self.assertIsNone(auto.refusal(flow, "baseline", batch[:1], None, lines=True))
        self.assertIsNone(auto.refusal(flow, "baseline", None, None, lines=True), "no batch shown, no limit judged")

    def test_a_preserving_refactoring_needs_no_test_file_and_other_approvals_no_scope_reason(self):
        flow = pending(test_files=[], verification="preserve")
        auto = main.Auto("run --auto")
        self.assertEqual(auto.refusal(flow, "baseline", None, None), UNTESTED)
        flow.task["kind"] = "refactor"
        self.assertIsNone(auto.refusal(flow, "baseline", None, None))
        flow = pending(risk="deep", test_files=[])
        flow.scope_warning.return_value = LARGE
        flow.test_updates.return_value = [{"path": "tests/test_b.py"}]
        self.assertIsNone(auto.refusal(flow, "plan", None, None, asked=True), "only the scope approval has them")
        self.assertEqual(auto.refusal(flow, "plan", None, None), "the task's risk is deep, which a person approves")

    def test_a_final_approval_needs_a_commit_to_offer_or_a_patch_the_owner_chose(self):
        flow, auto = pending(), main.Auto("run --auto")
        self.assertEqual(auto.refusal(flow, "final", None, None), UNCOMMITTED)
        self.assertIsNone(auto.refusal(flow, "final", None, "verrun/F001"))
        flow.data["patch_delivery"] = True
        self.assertIsNone(auto.refusal(flow, "final", None, None))


class ApprovalBoundary(unittest.TestCase):
    """Who answers an approval. Nothing here may start a model call, whoever answers and whatever the answer."""

    def approve(self, flow, auto=None, *, summary="Scope", answer=False):
        seen, output = {}, StringIO()

        def approve(name, confirm, **actor):
            seen.update(actor=actor, answer=confirm(name, {"scope": {}}))
            return bool(seen["answer"])

        flow.approve.side_effect = approve
        shown = {"side_effect": summary} if isinstance(summary, Exception) else {"return_value": summary}
        with patch.object(main.views, "approval_summary", **shown), \
                patch.object(main.views, "approved_text", return_value="Approved"), \
                patch.object(main, "terminal_confirm", return_value=answer) as confirm, \
                patch.object(main, "terminal_answer", side_effect=AssertionError("unexpected question")), \
                redirect_stdout(output), redirect_stderr(output):
            done = main.approval_boundary(flow, auto=auto)
        flow.invoke.assert_not_called()
        return done, seen, confirm, output.getvalue()

    def test_a_command_without_auto_asks_the_owner_and_stores_no_actor(self):
        done, seen, confirm, said = self.approve(pending())
        self.assertFalse(done)
        self.assertEqual((confirm.call_args.args, confirm.call_args.kwargs),
                         (("baseline", {"scope": {}}, "Scope"), {"commit": None}))
        self.assertEqual(seen["actor"], {})
        self.assertIn("Not approved. Nothing was changed.", said)

    def test_an_unattended_run_approves_in_its_own_name_and_grants_the_batch_it_showed(self):
        flow = pending()
        done, seen, confirm, said = self.approve(flow, main.Auto("run --auto"))
        self.assertTrue(done)
        confirm.assert_not_called()
        self.assertEqual(seen, {"actor": {"actor": "automatic · run --auto"}, "answer": "commit"})
        flow.grant.assert_called_once_with([])
        self.assertIn("Approved Automatically, by run --auto", said)

    def test_an_unattended_run_stops_at_a_sixteenth_file_and_approves_nothing(self):
        flow = pending()
        flow.scope_warning.return_value = LARGE
        done, seen, confirm, said = self.approve(flow, main.Auto("run --auto"))
        self.assertFalse(done)
        confirm.assert_not_called()
        self.assertIs(seen["answer"], False)
        flow.grant.assert_not_called()
        self.assertIn(f"Automatic run stopped before this approval: {LARGE}. Nothing was approved.", said)

    def test_the_owner_at_the_terminal_answers_a_scope_warning_a_deep_risk_and_changed_lines(self):
        owner = main.Auto("run --auto", person=True)
        flow = pending()
        flow.scope_warning.return_value = LARGE
        done, seen, confirm, _ = self.approve(flow, owner, answer=True)
        self.assertEqual(confirm.call_args.args, ("baseline", {"scope": {}}, f"Scope\n\n{LARGE}."))
        self.assertEqual((done, seen["actor"]), (True, {}), "the answer is the owner's, stored as theirs")

        done, seen, confirm, said = self.approve(pending(risk="deep"), owner, answer=True)
        self.assertEqual(confirm.call_args.args, ("baseline", {"scope": {}}, "Scope"))
        self.assertEqual((done, seen["actor"]), (True, {}))
        self.assertIn("the task's risk is deep, which a person approves. You are asked here", said)

        flow = pending()
        flow.test_updates.return_value = [{"path": "tests/test_b.py"}]
        done, seen, confirm, _ = self.approve(flow, owner)
        self.assertTrue(confirm.call_args.args[2].startswith("Scope\n\n[VERRUN] Automatic run · the specification "
                                                             "changes existing test lines, which a person approves."))
        self.assertEqual((done, seen["actor"]), (False, {}))

    def test_a_scope_warning_that_cannot_be_shown_is_not_asked_and_not_approved(self):
        flow = pending()
        flow.scope_warning.return_value = LARGE
        done, seen, confirm, said = self.approve(flow, main.Auto("run --auto", person=True), summary=KeyError("gone"))
        self.assertFalse(done)
        confirm.assert_not_called()
        self.assertIn("stopped before this approval: the scope requiring owner approval could not be displayed", said)


REPLAYS = "A resume replays this saved answer: add --retry-agent to ask again"
NO_CHANGES = f"The writer proposed no file changes; its reasons are in a.md. {REPLAYS}"
RESUME = "Continue from the saved checkpoint."
FIX = "Fix what stopped it, then continue from the saved checkpoint."


def stopped(stage, note="Stopped", resume="IMPLEMENTATION", **data):
    """A task as the next step reads it, stopped with this note at this checkpoint."""
    flow = Mock()
    flow.auto_flags = None
    flow.task = {"id": "F001"}
    flow.data = {"stage": stage, "resume_stage": resume, "approvals": {},
                 "events": [{"from": resume, "to": stage, "note": note}], **data}
    flow.calls_made.return_value = 6
    flow.security_review.return_value = False
    flow.review_corrections.return_value = 0
    flow.review_at_limit.return_value = None
    flow.recheck_refusal.side_effect = Blocked("no candidate to build again")
    return flow


class StoppedTask(unittest.TestCase):
    """The reason every client reads (stop_code) and the one step advised, for the same saved stop."""

    def test_retry_and_quota_helpers_are_still_available_through_views(self):
        note = views.ASKS_ANEW + "verrun resume F001 --retry-agent" + views.ASKS_ANEW_END
        self.assertTrue(views.asks_again(note, "F001", views.ASKS_ANEW, views.ASKS_ANEW_END))
        self.assertFalse(views.asks_again(note, "F002", views.ASKS_ANEW, views.ASKS_ANEW_END))
        quota = {"observed_at": "2026-12-25T12:00:00Z", "status": "allowed"}
        self.assertFalse(views.quota_returned(quota, quota["observed_at"], 0))
        self.assertTrue(views.quota_returned(quota, "2026-12-25T11:00:00Z", 0))

    def advice(self, flow, attention=None, approval=None):
        step = views.following(flow, attention)
        return views.stop_code(flow.data, attention, approval, step), step["text"], step["commands"]

    def test_what_needs_the_owner_comes_before_how_the_run_stopped(self):
        flow = stopped("BLOCKED", "Correction limit reached", stale=True, pending_scope={"entries": []},
                       delivered_by_hand={"at": "2026-12-01"})
        status, resume = views.command(flow, "status"), views.command(flow, "resume", live=True)
        with patch.object(views, "baseline_changes", return_value={"action": "inspect"}):
            self.assertEqual(self.advice(flow, "attention"), (
                "baseline_changed", "Resolve the baseline comparison problem and check status again.", [status]))
        del flow.data["stale"]
        self.assertEqual(self.advice(flow, "locked by another command"), (
            "scope_extension", "Review the additional scope, then resume the saved work.",
            [views.command(flow, "approve"), resume]))
        del flow.data["pending_scope"]
        self.assertEqual(self.advice(flow, "locked by another command"),
                         ("attention", "Resolve this, then look at the task again.", [status]))
        code, text, _ = self.advice(flow)
        self.assertEqual((code, text.startswith("Read the task, then finish it yourself or give it up.")),
                         ("correction_limit", True))

    def test_a_task_finished_by_hand_has_nothing_to_run_whatever_else_its_state_says(self):
        flow = stopped("CANCELLED", "Requested from terminal", stale=True, delivered_by_hand={"at": "2026-12-01"})
        code, text, commands = self.advice(flow)
        self.assertEqual((text, commands), ("Finished by hand. Nothing more to run.", [views.command(flow, "report")]))
        self.assertEqual(code, "baseline_changed", "the code still reports the changed baseline first")

    def test_each_saved_stop_has_one_code_and_one_way_on(self):
        resume = "resume"
        fresh = ("Read the writer's report, then request a fresh answer with a new model call.", ["--retry-agent"])
        cases = (
            ("BLOCKED", "Tests failed", {}, "blocked", FIX, [()]),
            ("FAILED", "codex: process_error", {}, "failed", FIX, [()]),
            ("PAUSED", "Interrupted by owner; saved checkpoint, rerun resume", {}, "paused", RESUME, [()]),
            ("CANCELLED", "Requested from terminal", {}, "cancelled", RESUME, [()]),
            ("BLOCKED", NO_CHANGES, {}, "blocked", fresh[0], [("--retry-agent",)]),
            ("BLOCKED", f"{NO_CHANGES}, or --recheck to build the same candidate", {}, "blocked", fresh[0],
             [("--retry-agent",)]),
            ("BLOCKED", f"tests/test_a.py: refused. {REPLAYS}", {"resume_stage": "REFINING"}, "blocked",
             "The saved refinement proposed a change of existing test lines that was refused. Request a fresh "
             "refinement with a new model call.", [("--retry-agent",)]),
            ("BLOCKED", "Plan revision limit reached", {"plan": {"sha256": "p"}}, "plan_limit", None, None),
        )
        for stage, note, data, code, text, commands in cases:
            with self.subTest(stage=stage, note=note):
                flow = stopped(stage, note, **{"resume": data.pop("resume_stage", "IMPLEMENTATION")}, **data)
                found = self.advice(flow)
                self.assertEqual(found[0], code)
                if text:
                    self.assertEqual(found[1:], (text, [views.command(flow, resume, *extra, live=True)
                                                        for extra in commands]))
        flow = stopped("BLOCKED", "Plan revision limit reached", plan={"sha256": "p"})
        self.assertEqual(self.advice(flow)[2], [views.command(flow, "show", "--plan"),
                                                views.command(flow, "close", "--delivered-by-hand"),
                                                views.command(flow, "cancel")])

    def test_a_stop_before_the_first_refinement_refines_and_a_recheck_is_offered_only_when_it_can_run(self):
        flow = stopped("BLOCKED", "Tests failed", resume="BACKLOG")
        self.assertEqual(self.advice(flow), (
            "blocked", "Fix what stopped it, then refine the request against the repository (one model call).",
            [views.command(flow, "refine", live=True)]))
        flow = stopped("BLOCKED", f"{NO_CHANGES}, or --recheck to build the same candidate")
        flow.recheck_refusal.side_effect = None
        flow.recheck_refusal.return_value = None
        self.assertEqual(self.advice(flow), (
            "blocked", "Choose one. Recheck the same candidate or request a fresh writer answer.",
            [views.command(flow, "resume", "--recheck", live=True),
             views.command(flow, "resume", "--retry-agent", live=True)]))

    def test_a_used_up_call_limit_asks_for_a_higher_one_and_a_quota_stop_for_another_way(self):
        flow = stopped("PAUSED", "Model call limit reached: 6 of 6 used")
        with patch.object(views, "roles_for", return_value=["developer"]):
            code, text, commands = self.advice(flow)
        self.assertEqual((code, commands),
                         ("call_limit", [views.command(flow, "resume", "--auto", "--max-calls", "N")]))
        self.assertEqual(text, "N is the most calls the task may use in all. It has used 6. It needs 1 more. "
                               "Raising the limit is your decision.")
        flow = stopped("BLOCKED", "codex: quota")
        way = {"text": "Another provider", "commands": ["resume --provider claude"]}
        with patch.object(views, "quota_advice", return_value=way) as quota:
            self.assertEqual(self.advice(flow), ("blocked", way["text"], way["commands"]))
        quota.assert_called_once_with(flow)

    def test_a_task_that_only_waits_reports_the_approval_and_goes_on_from_its_stage(self):
        flow = stopped("REFINED", refinement={"outcome": "ready"})
        self.assertEqual(self.advice(flow, approval="scope"), (
            "approval", "Read the specification, then approve its scope.",
            [views.command(flow, "show"), views.command(flow, "approve")]))
        self.assertIsNone(views.stop_code(flow.data, None, None, {"commands": []}))


REQUEST = "Make add return the sum of its arguments."
SUGGESTION = {"title": "Fix add so that it adds.", "benefit": "Sums are right.", "verification": "add(2, 3) is 5",
              "evidence": ["calc.py:2 returns a - b", "calc.py:2 returns a - b", "no test calls add"],
              "files": ["tests/test_calc.py", "src/calc.py"], "paths": ["src/calc.py", "README.md"],
              "analysis": {"pipeline": "fast", "risk": "low"}}


class SuggestionReuse(unittest.TestCase):
    """When a recorded suggestion stands in for the refiner, and the reason stored when it does not."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.task = {"id": "F001", "directory": "task", "title": "Fix add", "kind": "bug",
                     "intake_hash": sha(REQUEST.encode())}
        cfg = {"verrun": {"local_directory": ".verrun/local"}, "quality": {"red": {"argv": ["python3"]}},
               "pipelines": {"fast": {}},
               "file_rules": SimpleNamespace(writable_test=lambda path: path.startswith("tests/"),
                                             writable_production=lambda path: path.startswith("src/"))}
        manifest = {"src/calc.py": {"kind": "F"}, "tests/test_calc.py": {"kind": "M"}}
        state = Mock(data={"stage": "BACKLOG", "pipeline": "fast",
                           "baseline": {"commit": "c", "fingerprint": "f", "manifest": manifest}})
        self.flow = workflow.Workflow(Path(folder.name), cfg, self.task, state, None, None)
        self.flow.owner_pipeline = "fast"  # the owner's choice: no recommendation is weighed
        self.spec = f"# F001 · Fix add\n\n## Request\n\n{REQUEST}\n"

    def examine(self, item=SUGGESTION, *, seen=None, spec=None, validate=None):
        """What suggested_refinement returns, the stored refusal, and how the record was looked up."""
        def find(root, cfg, local, baseline, kind, request, noted):
            noted.update(seen or {})
            return (item, "suggest-refiner-1") if item else None

        judged = validate or (lambda root, cfg, task, detail, content: {**detail, "judged": True})
        with patch.object(suggest, "matching_suggestion", side_effect=find) as lookup, \
                patch.object(workflow, "validate_refinement", side_effect=judged) as judge:
            result = self.flow.suggested_refinement(self.spec if spec is None else spec)
        return result, self.flow.reuse_refused, lookup, judge

    def test_only_the_request_as_it_was_registered_is_looked_up(self):
        edited = (self.spec + "More.\n", self.spec[:-1], self.spec.replace("Fix add", "Fix sub"), "")
        for spec in edited:
            with self.subTest(spec=spec):
                result, refused, lookup, _ = self.examine(spec=spec)
                self.assertEqual((result, refused, lookup.call_count), (None, None, 0))
        self.task["title"] = ""
        self.assertEqual(self.examine(spec="# F001 · \n\n## Request\n\n" + REQUEST + "\n")[:2], (None, None))

    def test_a_task_that_cannot_reuse_is_looked_up_only_to_say_why(self):
        cases = (({"kind": "feature"}, "kind"), ({"imported": True}, "task"), ({"dependencies": ["F000"]}, "task"))
        for change, reason in cases:
            with self.subTest(change=change):
                self.task.update(kind="bug", imported=False, dependencies=[])
                self.task.update(change)
                result, refused, lookup, judge = self.examine()
                self.assertEqual((result, refused), (None, {"reason": reason, "item": SUGGESTION}))
                self.assertEqual((lookup.call_count, judge.call_count), (1, 0))
                kept = {"title": "kept"}
                self.assertEqual(self.examine(None, seen={"reason": "source", "item": kept})[1],
                                 {"reason": reason, "item": kept}, "the record did not hold: the task's reason is given")
                self.assertEqual(self.examine(None)[:2], (None, None), "no record holds the request: nothing to say")
        self.task.update(kind="improvement", imported=False, dependencies=[])
        self.flow.cfg["quality"] = {}
        self.assertEqual(self.examine()[1], {"reason": "task", "item": SUGGESTION}, "no RED command is configured")

    def test_a_record_that_does_not_hold_gives_its_own_reason(self):
        kept = {"title": "kept"}
        self.assertEqual(self.examine(None, seen={"reason": "evidence", "item": kept})[:2],
                         (None, {"reason": "evidence", "item": kept}))
        self.assertEqual(self.examine(None)[:2], (None, None))

    def test_a_suggestion_is_refused_for_its_scope_pipeline_title_or_specification_in_that_order(self):
        def refused(**change):
            return self.examine({**SUGGESTION, **change})[1]

        many = ["tests/test_calc.py", "src/calc.py", "src/a.py", "README.md"]
        for files in (many, ["tests/test_calc.py", "tests/test_b.py", "src/calc.py"], ["src/calc.py", "src/b.py"],
                      ["tests/test_calc.py", "README.md"], ["tests/test_calc.py", "src/calc.py", "src/calc.py"]):
            with self.subTest(files=files):
                item = {**SUGGESTION, "files": files, "title": "x" * 61, "analysis": {"pipeline": "other"}}
                self.assertEqual(self.examine(item)[1], {"reason": "scope", "item": item})
        self.assertEqual(refused(title="x" * 61, analysis={"pipeline": "other"})["reason"], "pipeline")
        self.assertEqual(refused(title="x" * 61)["reason"], "title")
        result, stored, _, judge = self.examine(validate=Mock(side_effect=Blocked("Refined specification refused")))
        self.assertEqual((result, stored, judge.call_count), (None, {"reason": "specification", "item": SUGGESTION}, 1))

    def test_a_reused_suggestion_gives_the_specification_its_scope_and_the_record_it_came_from(self):
        result, refused, lookup, judge = self.examine()
        content, detail, record, requested = result
        self.assertIsNone(refused)
        self.assertEqual((record, requested), ("suggest-refiner-1", ["src/calc.py"]))
        self.assertEqual(lookup.call_args.args[4:6], ("bug", REQUEST))
        root, cfg, task, judged, text = judge.call_args.args
        self.assertEqual((root, cfg, task, text), (self.flow.root, self.flow.cfg, self.task, content))
        self.assertEqual(judged, {
            "pipeline": "fast", "risk": "low", "outcome": "ready", "title": "Fix add so that it adds.",
            "verification": "red", "paths": ["src/calc.py", "README.md"],
            "findings": ["calc.py:2 returns a - b", "no test calls add"], "test_files": ["tests/test_calc.py"],
            "implementation_files": ["src/calc.py"], "test_updates": []})
        self.assertEqual(detail, {**judged, "judged": True})
        self.assertTrue(content.startswith("# F001 · Fix add so that it adds\n\n## Problem\n\n"))
        self.assertEqual([line[3:] for line in content.splitlines() if line.startswith("## ")], list(HEADINGS))
        for part in (f"## Requirements\n\n{REQUEST}\n", "## User value\n\nSums are right.\n",
                     "## Current behavior\n\n- calc.py:2 returns a - b\n- no test calls add\n",
                     "## Acceptance criteria\n\nadd(2, 3) is 5\n", "## Scope\n\n- `tests/test_calc.py`\n- `src/calc.py`\n"):
            self.assertIn(part, content)
        self.assertTrue(content.endswith("before changing production code.\n"))


if __name__ == "__main__":
    unittest.main()
