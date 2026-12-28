"""The decision modules on plain values: no task, no workflow, no terminal and no model.

approval_rules says why an automatic run leaves an approval to a person, stop_decisions why a task stopped
and which way on is advised, and suggestion_reuse whether a recorded suggestion can stand in for the refiner.
tests/test_decision_boundaries.py holds the same behaviour at the entries callers use.
"""
import ast
from dataclasses import fields
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE))

from verrun import main, views
from verrun.cli_commands import approval_rules
from verrun.cli_commands.approval_rules import Pending, refusal
from verrun.core import sha
from verrun.intake import HEADINGS
from verrun.task_views import stop_decisions
from verrun.task_views.stop_decisions import Stop
from verrun.workflow_steps import suggestion_reuse

MODULES = ("cli_commands/approval_rules.py", "cli_commands/automatic_run.py",
           "task_views/next_steps.py", "task_views/stop_decisions.py",
           "workflow_steps/suggestion_reuse.py", "workflow_steps/review_progress.py")
LARGE = "Large scope · 16 files. Consider splitting the task before approving more than 15 files"
TOGETHER = "A person must approve changing an authoritative OpenAPI contract and a registered migration together"


def imports(path):
    """The absolute module names a file one folder below the package imports, anywhere in it."""
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            package = ["verrun", path.parent.name][:3 - node.level] if node.level else []
            base = ".".join([*package, *([node.module] if node.module else [])])
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


class Boundaries(unittest.TestCase):
    def test_no_decision_module_imports_an_entry_it_was_taken_from(self):
        entries = {"verrun.main", "verrun.workflow", "verrun.views", "verrun.suggest", "verrun.controller"}
        for name in MODULES:
            with self.subTest(module=name):
                found = imports(SOURCE / "verrun" / name)
                self.assertTrue(found and all(item.split(".")[0] in {"verrun", "dataclasses", "functools", "shlex"}
                                              for item in found), found)
                self.assertEqual(sorted(item for item in found
                                        if any(item == entry or item.startswith(entry + ".") for entry in entries)), [])

    def test_the_readers_supply_every_fact_the_decisions_are_given(self):
        task = approval_rules.TaskFacts(SimpleNamespace(person=True), Mock(), "final", None, None, False, False)
        saved = views.StopFacts({"stage": "REFINED"}, flow=Mock(), following={})
        for reader, facts in ((task, Pending), (saved, Stop)):
            self.assertEqual([field.name for field in fields(facts) if not hasattr(type(reader), field.name)
                              and field.name not in vars(reader)], [], facts.__name__)


class AutomaticApprovalRules(unittest.TestCase):
    def test_each_rule_needs_only_its_own_facts(self):
        cases = (
            (Pending("new source baseline", person=True, asked=True), "changed since the last approval"),
            (Pending("baseline", scope_warning=LARGE), LARGE),
            (Pending("baseline", scope_warning=TOGETHER), TOGETHER),
            (Pending("plan", risk="deep"), "the task's risk is deep, which a person approves"),
            (Pending("baseline", test_updates=True), "changes existing test lines"),
            (Pending("baseline", contradictions=("LICENSE",)), "`LICENSE` is named by the specification"),
            (Pending("baseline", untested_production=True), "names no test file"),
            (Pending("plan", calls=7, budget=6), "would use 7 model calls, more than the 6"),
            (Pending("final"), "no local commit can be made"),
        )
        for pending, reason in cases:
            with self.subTest(pending=pending):
                self.assertIn(reason, refusal(pending))
        allowed = (
            Pending("baseline"), Pending("baseline", person=True, scope_warning=LARGE),
            Pending("baseline", risk="deep", asked=True, test_updates=True, contradictions=("LICENSE",),
                    untested_production=True),
            Pending("baseline", test_updates=True, lines=True), Pending("baseline", risk="security"),
            Pending("plan", scope_warning=LARGE, test_updates=True, contradictions=("LICENSE",),
                    untested_production=True),
            Pending("baseline", calls=6, budget=6), Pending("final", commit_offer=True),
            Pending("final", patch_delivery=True),
        )
        for pending in allowed:
            with self.subTest(pending=pending):
                self.assertIsNone(refusal(pending))

    def test_a_new_rule_is_one_function_in_its_place(self):
        # An example, not a rule of the engine: a scope that shares a file with another open task.
        def shared_with_open_task(pending):
            if pending.label == approval_rules.SCOPE and not pending.asked and pending.shared:
                return f"{', '.join(pending.shared)} is also in the scope of an open task, so a person decides the order"

        rules = (*approval_rules.RULES[:6], shared_with_open_task, *approval_rules.RULES[6:])
        plain = {field.name: field.default for field in fields(Pending)[1:]}
        alone = SimpleNamespace(**{**plain, "label": "baseline", "shared": (), "calls": 9, "budget": 6})
        shared = SimpleNamespace(**{**vars(alone), "shared": ("src/a.py",)})
        self.assertIn("more than the 6", refusal(alone, rules))
        self.assertEqual(refusal(shared, rules), "src/a.py is also in the scope of an open task, so a person "
                                                 "decides the order", "a scope reason comes before the call limit")
        self.assertIsNone(refusal(SimpleNamespace(**{**vars(shared), "asked": True, "calls": None}), rules))
        self.assertIn("more than the 6", refusal(shared), "the rules of the engine are unchanged")

    def test_a_rule_that_is_not_reached_reads_nothing_from_the_task(self):
        flow = Mock()
        flow.data = {"refinement": {"risk": "low"}}
        facts = approval_rules.TaskFacts(SimpleNamespace(person=False), flow, "new source baseline", [{}], None,
                                         False, False)
        self.assertIn("changed since the last approval", refusal(facts))
        self.assertEqual(flow.method_calls, [])
        facts = approval_rules.TaskFacts(SimpleNamespace(person=False), flow, "baseline", None, None, False, False)
        flow.scope_warning.return_value = LARGE
        self.assertEqual(refusal(facts), LARGE)
        self.assertEqual([call[0] for call in flow.method_calls], ["scope_warning"])

    def test_the_owner_answers_only_what_is_theirs_and_never_after_a_refusal(self):
        def asks(**given):
            facts = {"automatic": True, "risk": None, "lines": False, "label": "baseline", "scope_warning": None,
                     "refused": False, "shown": True, **given}
            return approval_rules.asks_owner(**facts)

        self.assertEqual(asks(automatic=False), "own")
        self.assertIsNone(asks())
        self.assertEqual(asks(risk="deep", lines=True, scope_warning=LARGE), "risk")
        self.assertEqual(asks(lines=True, scope_warning=LARGE), "lines")
        self.assertIsNone(asks(lines=True, label="plan"))
        self.assertEqual(asks(scope_warning=LARGE), "scope")
        self.assertIsNone(asks(scope_warning=LARGE, shown=False), "a warning that cannot be shown is not asked")
        for own in ({"risk": "deep"}, {"lines": True}, {"scope_warning": LARGE}):
            self.assertIsNone(asks(refused=True, **own), "a refused approval is not put to the owner")
        self.assertEqual(main.PERSON_RISKS, approval_rules.PERSON_RISKS)


class StopDecisions(unittest.TestCase):
    def test_one_saved_stop_gives_one_code_and_one_step(self):
        note = "A resume replays this saved answer: add --retry-agent to ask again"
        cases = (
            (Stop("CANCELLED", hand_delivered=True, drift=True), "baseline_changed", "finished_by_hand"),
            (Stop("BLOCKED", drift=True, pending_scope=True, attention="locked", limit="plan"),
             "baseline_changed", "baseline"),
            (Stop("BLOCKED", pending_scope=True, attention="locked", limit="plan"), "scope_extension", "scope_extension"),
            (Stop("BLOCKED", attention="locked", limit="plan"), "attention", "attention"),
            (Stop("BLOCKED", reason="codex: quota", limit="correction"), "correction_limit", "quota"),
            (Stop("BLOCKED", resume_stage="BACKLOG", limit="correction"), "correction_limit", "refine"),
            (Stop("PAUSED", budget=object(), requires_limit=True), "call_limit", "raise_limit"),
            (Stop("BLOCKED", budget=object()), "blocked", "fix_and_resume"),
            (Stop("BLOCKED", limit="plan"), "plan_limit", "limit"),
            (Stop("BLOCKED", "REFINING", f"refused. {note}"), "blocked", "fresh_answer"),
            (Stop("PAUSED"), "paused", "resume"), (Stop("CANCELLED"), "cancelled", "resume"),
            (Stop("FAILED"), "failed", "fix_and_resume"),
            (Stop("FINAL_APPROVAL_REQUIRED", approval="final"), "approval", "stage"),
            (Stop("PLANNING"), None, "stage"),
        )
        for stop, code, step in cases:
            with self.subTest(stop=stop):
                self.assertEqual((stop_decisions.stop_code(stop), stop_decisions.advised_step(stop)), (code, step))

    def test_a_replayed_answer_is_recognised_by_stage_and_exact_wording(self):
        replays = stop_decisions.REPLAYS
        empty = f"The writer proposed no file changes; its reasons are in a.md. {replays}"
        again = f"No progress: same. {stop_decisions.ASKS_ANEW}./verrun resume F001 --retry-agent" \
                f"{stop_decisions.ASKS_ANEW_END}tasks/F001.md"
        cases = (
            (Stop("BLOCKED", "REFINING", f"refused. {replays}"), "refinement"),
            (Stop("BLOCKED", "REFINING", f"refused. {replays}."), None),
            (Stop("BLOCKED", "TEST_IMPLEMENTATION", empty), "writer"),
            (Stop("BLOCKED", "TEST_IMPLEMENTATION", empty + stop_decisions.RECHECK), "writer"),
            (Stop("BLOCKED", "IMPLEMENTATION", empty + stop_decisions.RECHECK), "writer_or_recheck"),
            (Stop("BLOCKED", "IMPLEMENTATION", again, "F001"), "refused_again"),
            (Stop("BLOCKED", "IMPLEMENTATION", again, "F002"), None),
            (Stop("BLOCKED", "FINAL_REVIEW", empty), None), (Stop("PAUSED", "IMPLEMENTATION", empty), None),
        )
        for stop, kind in cases:
            with self.subTest(stop=stop):
                self.assertEqual(stop_decisions.replayed_answer(stop), kind)

    def test_quota_advice_keeps_to_providers_that_can_answer(self):
        now = 1_000
        latest = {"claude": {"status": "rejected", "resets_at": now + 60}, "codex": {"status": "allowed", "observed_at": "2"},
                  "gemini": {"status": "rejected", "resets_at": now - 60, "observed_at": "1"}}
        providers = {"claude": {}, "codex": {}, "gemini": {}, "local": {}}
        self.assertEqual(stop_decisions.other_providers(providers, latest, {"provider": "codex", "finished_at": "1"}, now),
                         (["codex", "gemini", "local"], [now + 60]))
        self.assertEqual(stop_decisions.other_providers(providers, latest, {"provider": "codex", "finished_at": "2"}, now),
                         (["gemini", "local"], [now + 60]))
        self.assertEqual(stop_decisions.other_providers({"claude": {}}, latest, {}, now), ([], [now + 60]))
        spent = {"provider": "gemini", "finished_at": "2"}
        self.assertEqual(stop_decisions.independent_quota(providers, latest, spent, now, "claude"), ("wait_until", now + 60))
        self.assertEqual(stop_decisions.independent_quota(providers, latest, spent, now, "Review failed"), ("wait", None))
        self.assertEqual(stop_decisions.independent_quota(providers, latest, {**spent, "finished_at": "1"}, now, "x"),
                         ("lifted", None))
        self.assertEqual(stop_decisions.last_quota_failure([{"failure_kind": "quota", "finished_at": "1", "provider": "a"},
                                                            {"failure_kind": "timeout", "finished_at": "3"},
                                                            {"failure_kind": "quota", "finished_at": "2", "provider": "b"}]
                                                           )["provider"], "b")
        self.assertEqual(stop_decisions.last_quota_failure([]), {})


class SuggestionReuse(unittest.TestCase):
    def test_a_suggestion_is_tried_once_before_the_first_refinement_and_never_for_a_fresh_answer(self):
        self.assertTrue(suggestion_reuse.allowed("BACKLOG", None, False))
        for stage, provider, fresh in (("REFINING", None, False), ("REFINED", None, False), ("BACKLOG", "claude", False),
                                       ("BACKLOG", None, True)):
            self.assertFalse(suggestion_reuse.allowed(stage, provider, fresh))

    def test_the_request_counts_only_while_the_specification_is_nothing_else(self):
        request = "Make add return the sum."
        task = {"id": "F001", "title": "Fix add", "intake_hash": sha(request.encode())}
        spec = f"# F001 · Fix add\n\n## Request\n\n{request}\n"
        self.assertEqual(suggestion_reuse.registered_request(task, spec), request)
        for other in (spec + "\n", spec[:-1], spec.replace("sum", "difference"), spec.replace("F001", "F002")):
            self.assertIsNone(suggestion_reuse.registered_request(task, other))
        self.assertIsNone(suggestion_reuse.registered_request({**task, "title": None}, spec))

    def test_the_scope_is_one_test_file_and_one_production_file(self):
        rules = SimpleNamespace(writable_test=lambda path: path.startswith("tests/"),
                                writable_production=lambda path: path.startswith("src/"))
        split = suggestion_reuse.one_test_one_production
        self.assertEqual(split(["src/a.py", "tests/test_a.py", "CHANGELOG.md"], rules),
                         (["tests/test_a.py"], ["src/a.py", "CHANGELOG.md"]))
        for files in (["src/a.py"], ["tests/test_a.py"], ["tests/test_a.py", "tests/test_b.py", "src/a.py"],
                      ["tests/test_a.py", "src/a.py", "src/b.py"], ["tests/test_a.py", "src/a.py", "src/a.py"],
                      ["tests/test_a.py", "src/a.py", "CHANGELOG.md", "README.md"]):
            self.assertIsNone(split(files, rules), files)

    def test_the_built_refinement_names_existing_files_once_and_every_heading(self):
        item = {"title": "Fix add", "benefit": "Right sums", "verification": "add(2, 3) is 5",
                "files": ["tests/test_a.py", "src/a.py"], "paths": ["src/a.py", "docs/guide.md"],
                "analysis": {"pipeline": "fast", "risk": "low"}}
        manifest = {"src/a.py": {"kind": "X"}, "tests/test_a.py": {"kind": "M"}}
        detail = suggestion_reuse.refinement_details(item, manifest, ["tests/test_a.py"], ["src/a.py"], ["found"])
        self.assertEqual(detail["paths"], ["src/a.py", "docs/guide.md"])
        self.assertEqual((detail["outcome"], detail["verification"], detail["test_updates"], detail["pipeline"]),
                         ("ready", "red", [], "fast"))
        text = suggestion_reuse.specification("F001", "Fix add", "Make it add.", item, ["found"])
        self.assertEqual([line[3:] for line in text.splitlines() if line.startswith("## ")], list(HEADINGS))
        self.assertIn("## Current behavior\n\n- found\n", text)


if __name__ == "__main__":
    unittest.main()
