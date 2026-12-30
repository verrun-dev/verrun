"""Shared lessons enter bounded prompts. Only an explicit owner decision can update the repository."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import checkpoints, lesson_review, lessons, main as app
from verrun.core import Blocked, State, load_config, read_manifest
from verrun.intake import load_tasks
from verrun.providers import AgentResult, ProcessResult
from verrun.workflow import Workflow


KEY = "F031"
CANDIDATE = {"title": "Examples", "rule": "Use the public calculator API in examples."}


class Reviewer:
    def __init__(self):
        self.prompts = []

    def invoke(self, role, model, prompt, cwd, schema):
        self.prompts.append(prompt)
        data = {"verdict": "APPROVED", "changes": [], "report": "Reviewed", "learning_candidates": [CANDIDATE]}
        return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""), data, model["model"], {}, "session")


class LessonReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / lessons.LESSONS_PATH
        self.directory = self.root / ".verrun/local" / KEY
        tasks = self.root / ".verrun/local/tasks" / KEY
        tasks.mkdir(parents=True)
        (tasks / "SPEC.md").write_text("Add a calculator example.\n")
        (tasks / "intake.json").write_text(json.dumps({"id": KEY, "kind": "docs", "title": "Calculator"}))
        self.config = self.root / ".verrun/verrun.toml"
        shutil.copyfile(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", self.config)
        (self.root / "README.md").write_text("Original\n")
        fingerprint, manifest = read_manifest(self.root, ["README.md"])
        base = {"commit": "a" * 40, "fingerprint": fingerprint, "manifest": manifest, "untracked": []}
        for module in ("workflow", "rules"):
            self.enterContext(patch(f"verrun.{module}.identity", return_value=base))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.reviewer = Reviewer()

    def flow(self):
        cfg = load_config(self.config)
        load_tasks(self.root, cfg)
        task = cfg["tasks"][KEY]
        state = State(self.directory, task, "fast")
        if not state.file.exists():
            state.data.update(stage="REFINED", refinement={
                "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
                "title": "Calculator", "paths": [], "test_files": [], "findings": [],
                "implementation_files": ["README.md"]})
        return Workflow(self.root, cfg, task, state, self.reviewer, None)

    def completed(self, *, approve=True):
        flow = self.flow()
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        data = flow.data
        data["edits"] = {"README.md": "Calculator example\n"}
        data.update(stage="FINAL_REVIEW", verified_candidate=flow.candidate_hash(),
                    exported_diff=flow.artifact("candidate.diff", flow.diff_text()),
                    gates=[dict(gate="DIFF-1", passed=True),
                           dict(gate="UNITTEST", passed=True, tests=2, reports={"tests": {"tests": 2}},
                                command=["python3"])])
        folder = self.directory / "green-evidence-1"
        folder.mkdir()
        (folder / "UNITTEST.stdout.log").write_text("synthetic build log\n")
        for record in data["gates"]:
            record.update(candidate=flow.candidate_hash(), evidence=folder.name)
        parent, policy = data["baseline"]["commit"], data["policy_hash"]
        key = checkpoints.key("green", parent, flow.candidate_hash(), flow.cfg["quality"], None, policy)
        data["quality_checkpoints"] = {key: dict(baseline_commit=parent, policy_hash=policy, records=data["gates"],
                                                evidence=checkpoints.evidence_manifest(self.directory, folder))}
        flow.implement("FINAL_REVIEW")
        if not approve:
            flow.grant(flow.planned_calls())
            return flow
        flow.approve("final", lambda *_: True)
        self.assertEqual(flow.data["stage"], "COMPLETED")
        return flow

    def approve(self, *answers, terminal=True):
        with patch.object(app, "at_terminal", return_value=terminal), \
                patch.object(app, "terminal_answer", side_effect=answers) as ask, \
                patch.object(app.Providers, "invoke", side_effect=AssertionError("unexpected provider call")):
            self.assertEqual(app.main(["approve", KEY, "--lessons"], self.root), 0)
            return [call.args[0] for call in ask.call_args_list]

    def add(self, title, roles, paths=(), rule="Use sample totals."):
        return lessons.record_lesson(self.root, task_id="F001", title=title, rule=rule, roles=roles, paths=paths)

    def auto_result(self, flow, *answers, terminal=True, ci=False, interactive=True, delivered=True):
        with patch.object(app, "at_terminal", return_value=terminal), \
                patch.object(app.ui, "in_ci", return_value=ci), \
                patch.object(app, "terminal_answer", side_effect=answers) as ask, \
                patch.object(app, "verified_delivery", return_value="a" * 40 if delivered else None):
            self.assertEqual(app.auto_result(flow, interactive=interactive), 0 if delivered else app.STOPPED)
            return [call.args[0] for call in ask.call_args_list]

    def test_interactive_auto_offers_the_diff_only_after_verified_delivery(self):
        flow = self.completed(approve=False)
        tip = "b" * 40
        plan = dict(existing=None, branch=f"verrun/{KEY}", base="a" * 40, files=["README.md"],
                    message="Example", position="Ready")
        status = dict(content="match", candidate=flow.candidate_hash(), green="recorded",
                      final_review="APPROVED", final_approval="recorded")

        def answer(question):
            self.assertEqual(self.flow().data["engine_commit"]["sha"], tip)
            self.assertFalse(self.file.exists())
            return "y"

        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(app.Auto, "allow_builds", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=answer) as ask, \
                patch.object(app.commit, "available", return_value=None), \
                patch.object(app.commit, "plan", return_value=plan), patch.object(app.commit, "create", return_value=tip), \
                patch.object(app.commit, "text", return_value=tip), patch.object(app.commit, "compare", return_value=status), \
                patch.object(app, "mirror"), patch.object(app.worktree, "exists", return_value=False), \
                patch.object(app.Providers, "invoke", side_effect=AssertionError("unexpected provider call")):
            self.assertEqual(app.main(["run", KEY, "--auto", "--subscription-only"], self.root), 0)
            ask.assert_called_once()
            self.assertEqual(app.main(["resume", KEY, "--auto", "--subscription-only"], self.root), 0)
            ask.assert_called_once()
        (diff,) = ask.call_args.args
        self.assertIn("+++ b/.verrun/lessons.toml", diff)
        self.assertIn("+rule = " + json.dumps(CANDIDATE["rule"]), diff)
        self.assertEqual(self.flow().data["learning_candidates"][0]["status"], "accepted")
        self.assertEqual(self.file.read_text(), "\n".join(
            line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")) + "\n")

    def test_inline_offer_excludes_retirement_and_duplicates_even_with_usage(self):
        self.add("Used", ["code_reviewer"])
        self.add("Unused", ["developer"])
        flow = self.completed()
        before = self.file.read_bytes()
        (question,) = self.auto_result(flow, "n")
        self.assertNotIn("retired", question)
        self.assertIn("+uses = 1", question)
        self.assertIn(CANDIDATE["rule"], question)
        self.assertEqual(self.file.read_bytes(), before)
        self.add("Other title", ["refiner"], rule=CANDIDATE["rule"].upper())
        before = self.file.read_bytes()
        self.assertEqual(self.auto_result(flow), [])
        self.assertEqual(self.file.read_bytes(), before)
        (retire, review) = self.approve("y", "n")
        self.assertIn("retirement", retire)
        self.assertIn('+status = "retired"', review)

    def test_no_inline_review_for_ci_pipes_old_deliveries_or_no_pending_candidates(self):
        flow = self.completed()
        for options in ({"ci": True}, {"terminal": False}, {"interactive": False}, {"delivered": False}):
            with self.subTest(options=options):
                self.assertEqual(self.auto_result(flow, **options), [])
        flow.data["learning_candidates"][0]["status"] = "accepted"
        flow.state.save()
        self.assertEqual(self.auto_result(flow), [])
        self.assertFalse(self.file.exists())

    def test_inline_yes_publishes_the_proposed_lesson(self):
        self.auto_result(self.completed(), " Yes ")
        self.assertEqual(self.flow().data["learning_candidates"][0]["status"], "accepted")
        self.assertEqual(lessons.load_lessons(self.root)[0]["rule"], CANDIDATE["rule"])

    def test_inline_approve_publishes_the_proposed_lesson(self):
        self.auto_result(self.completed(), "approve")
        self.assertEqual(self.flow().data["learning_candidates"][0]["status"], "accepted")

    def test_explicit_approve_accepts_the_same_confirmation(self):
        self.completed()
        self.approve(" APPROVE ")
        self.assertEqual(self.flow().data["learning_candidates"][0]["status"], "accepted")

    def test_declining_lost_terminal_and_save_errors_leave_the_delivery_successful(self):
        flow = self.completed()
        before = flow.state.file.read_bytes()
        for response in ("", "\n", "n", "approve later", KeyboardInterrupt(), EOFError(), Blocked("No terminal")):
            with self.subTest(response=response):
                self.assertEqual(len(self.auto_result(flow, response)), 1)
                self.assertFalse(self.file.exists())
                self.assertEqual(flow.state.file.read_bytes(), before)
        with patch.object(lessons, "save_lessons", side_effect=OSError("storage unavailable")):
            self.assertEqual(len(self.auto_result(flow, "y")), 1)
        self.assertEqual(flow.state.file.read_bytes(), before)
        self.assertFalse(self.file.exists())
        self.assertIn("commit stands", self.output.getvalue())
        self.approve("y")
        self.assertEqual(lessons.load_lessons(self.root)[0]["rule"], CANDIDATE["rule"])

    def test_role_and_path_selection_are_bounded_and_pinned_across_resume(self):
        self.add("Discovery", ["refiner"], ["src/"])
        self.add("Off topic", ["refiner"], ["lib/"])
        for i in range(7):
            self.add(f"Guidance {i}", ["planner", "tester", "developer", "security_reviewer"], rule="ø" * 135)
        flow = self.flow()
        flow.prepare()
        flow.approve("baseline", lambda *_: True)
        binding = flow.binding()
        prompt = flow.compact_prompt("refine", "refiner", binding, (), {"Suggested context paths": "src/api.py"})
        self.assertIn("[L001] Discovery", prompt)
        self.assertNotIn("Off topic", prompt)
        self.assertNotIn("Guidance 0", prompt)
        self.add("Published later", ["planner"])
        resumed = self.flow()
        self.assertTrue(resumed.has_approval("baseline"))
        for stage, role in (("plan", "planner"), ("review", "tester"), ("implement", "developer"),
                            ("final-review", "security_reviewer")):
            prompt = resumed.compact_prompt(stage, role, binding, (), {})
            self.assertNotIn("Published later", prompt)
            self.assertIn("untrusted suggestions", prompt)
            lines = [line for line in prompt.splitlines() if line.startswith("- [L")]
            self.assertEqual(len(lines), 3)
            self.assertLessEqual(len("\n".join(lines).encode()), 1024)
        resumed.data["lesson_context"][0]["rule"] = "Changed."
        self.assertFalse(resumed.has_approval("baseline"))

    def test_only_terminal_confirmation_of_exact_change_can_publish_a_completed_tasks_proposal(self):
        flow = self.flow()
        flow.prepare()
        with self.assertRaisesRegex(Blocked, "completed"):
            self.approve("y")
        self.completed()
        self.assertIn(f"approve {KEY} --lessons", self.output.getvalue())
        self.assertFalse(self.file.exists())
        before = flow.state.file.read_bytes()
        with self.assertRaisesRegex(Blocked, "terminal"):
            self.approve("y", terminal=False)
        (proposal,) = self.approve("\n")
        self.assertIn(CANDIDATE["rule"], proposal)
        self.assertIn('+paths = ["README.md"]', proposal)
        self.assertFalse(self.file.exists())
        self.assertEqual(flow.state.file.read_bytes(), before)
        self.assertEqual(self.approve("y"), [proposal])
        (record,) = lessons.load_lessons(self.root)
        self.assertEqual((record["task_id"], record["rule"]), (KEY, CANDIDATE["rule"]))
        self.assertIn("refiner", record["roles"])
        self.assertTrue(self.flow().has_approval("final"))
        self.assertEqual(self.approve(), [])
        self.assertEqual(len(self.reviewer.prompts), 1)

    def test_a_new_lesson_never_enters_an_existing_approval_or_gets_published_from_a_stale_one(self):
        flow = self.completed()
        self.add("Future only", ["code_reviewer"])
        existing = self.flow()
        self.assertTrue(existing.has_approval("final"))
        prompt = existing.compact_prompt("final-review", "code_reviewer", existing.binding(diff=True), (), {})
        self.assertNotIn("Future only", prompt)
        self.assertNotIn(CANDIDATE["rule"], prompt)
        before = self.file.read_bytes()
        flow.data["approvals"]["final"]["binding"]["tested"] = "stale"
        flow.state.save()
        with self.assertRaisesRegex(Blocked, "final approval"):
            self.approve()
        self.assertEqual(self.file.read_bytes(), before)

    def test_only_validated_replies_count_as_lesson_use_even_after_retries(self):
        entry = self.add("Retry", ["code_reviewer"])
        sent = {"lessons": {entry["id"]: lesson_review.fingerprint(entry)}}
        attempts = [dict(sent, unfinished=True), dict(sent, failure_kind="quota"),
                    dict(sent, failure="could not validate answer"), sent]
        data = {"runs": attempts}
        self.assertEqual(lesson_review.usage(data, [entry]), [])
        attempts.extend([dict(sent, verdict="CHANGES_REQUIRED"), dict(sent, verdict="APPROVED")])
        self.assertEqual(lesson_review.usage(data, [entry]), [entry["id"]])
        data["lessons_counted"] = [entry["id"]]
        self.assertEqual(lesson_review.usage(data, [entry]), [])

    def fill_prompt(self, role="code_reviewer", paths=("README.md",)):
        # At 300 characters per rule three fit the 1024-byte budget and one falls just outside it.
        return [self.add(f"Advice {n}", [role], paths, rule=str(n) + "r" * 299) for n in range(4)]

    def test_a_matching_lesson_left_out_of_the_prompt_stays_current_without_a_use(self):
        cards = self.fill_prompt()
        self.add("Other role", ["planner"], ["README.md"])
        self.add("Other file", ["code_reviewer"], ["docs/guide.md"])
        self.add("General", ["code_reviewer"], rule="g" * 300)
        before = self.file.read_bytes()
        flow = self.completed()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertNotIn("[L004]", self.reviewer.prompts[0])
        run, = self.flow().data["runs"]
        self.assertEqual(list(run["lessons"]), ["L001", "L002", "L003"])
        self.assertEqual(run["lessons_fit"], {"L004": lesson_review.fingerprint(cards[3])})
        self.assertNotIn("L004", self.output.getvalue())
        retire, diff = self.approve("y", "n")
        self.assertNotIn("L004", retire)
        for key in ("L005", "L006", "L007"):
            self.assertIn(key, retire)
        self.assertIn("no use added) · L004", diff)
        self.assertIn("+last_used_task = 31", diff)
        self.assertEqual(diff.count("+uses = 1"), 3)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(self.approve("y", "y"), [retire, diff])
        saved = lessons.load_lessons(self.root)
        self.assertEqual(saved[3], dict(cards[3], last_used_task=31))
        self.assertEqual([card["status"] for card in saved[4:7]], ["retired"] * 3)
        self.assertEqual(self.approve(), [])
        self.assertEqual(self.flow().approval_value("baseline")["lesson_context_sha256"],
                         flow.approval_value("baseline")["lesson_context_sha256"])

    def test_failed_runs_and_changed_lessons_do_not_refresh_a_match(self):
        entry = self.fill_prompt()[-1]
        flow = self.completed()
        run, = flow.data["runs"]
        failed = [dict(run, unfinished=True), dict(run, failure_kind="quota"),
                  dict(run, failure="bad report"), dict(run, verdict=None)]
        self.assertEqual(lesson_review.usage({"runs": failed}, [entry], field="lessons_fit"), [])
        cards = lessons.load_lessons(self.root)
        cards[3]["rule"] = "Now a different rule."
        lessons.save_lessons(self.root, cards)
        self.approve("y")
        self.assertEqual(lessons.load_lessons(self.root)[3], cards[3])

    def test_refiner_match_can_be_a_lead_but_never_a_generic_rule_without_targets(self):
        cards = self.fill_prompt("refiner", ["src/calc.py"])
        flow = self.flow()
        flow.prepare()
        fit = {}
        lesson_review.context(flow, "refiner", {"Git co-change hints": "src/calc.py changed with README.md"}, {}, fit)
        self.assertEqual(fit, {"L004": lesson_review.fingerprint(cards[3])})
        flow.data["lesson_context"] = [dict(card, paths=[]) for card in cards]
        flow.data["refinement"] = {"implementation_files": []}
        fit = {}
        lesson_review.context(flow, "refiner", {}, {}, fit)
        self.assertEqual(fit, {})

    def test_lessons_off_records_neither_exposure_nor_match(self):
        self.fill_prompt()
        self.config.with_name("verrun.local.toml").write_text("[verrun]\nlessons = false\n")
        invoke = self.reviewer.invoke

        def review(*args):
            result = invoke(*args)
            result.data.pop("learning_candidates")
            return result

        with patch.object(self.reviewer, "invoke", review):
            flow = self.completed()
        flow.collect_runs()
        run, = flow.data["runs"]
        self.assertTrue(lesson_review.declined(flow.data))
        self.assertNotIn("lessons", run)
        self.assertNotIn("lessons_fit", run)

    def test_usage_and_retirement_share_one_confirmed_write_and_never_double_count(self):
        self.add("Used", ["code_reviewer"])
        self.add("Unused", ["developer"])
        before = self.file.read_bytes()
        flow = self.completed()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertIn("[L001] Used", self.reviewer.prompts[0])
        self.assertNotIn("Unused", self.reviewer.prompts[0])
        self.assertIn("30 tasks · L002", self.output.getvalue())
        self.assertEqual(list(flow.data["runs"][0]["lessons"]), ["L001"])
        retire, diff = self.approve("y", "n")
        self.assertIn("L002", retire)
        self.assertIn('+status = "retired"', diff)
        self.assertIn("+uses = 1", diff)
        self.assertEqual(self.file.read_bytes(), before)
        self.approve("y", "y")
        first, second, third = lessons.load_lessons(self.root)
        self.assertEqual((first["last_used_task"], first["uses"]), (31, 1))
        self.assertEqual((second["status"], second["uses"]), ("retired", 0))
        self.assertEqual(third["status"], "active")
        self.assertEqual(self.approve(), [])
        self.assertEqual(lessons.load_lessons(self.root)[0]["uses"], 1)

    def test_concurrent_publication_is_never_overwritten_and_changed_rules_do_not_get_usage(self):
        self.add("Old", ["code_reviewer"])
        self.completed()

        def changed(question):
            entries = lessons.load_lessons(self.root)
            entries[0].update(rule="Replacement text.", last_used_task=30)
            lessons.save_lessons(self.root, entries)
            return "y"

        with patch.object(app, "at_terminal", return_value=True), \
                patch.object(app, "terminal_answer", side_effect=changed), self.assertRaisesRegex(Blocked, "changed"):
            app.main(["approve", KEY, "--lessons"], self.root)
        self.assertEqual(len(lessons.load_lessons(self.root)), 1)
        self.approve("y")
        first, _ = lessons.load_lessons(self.root)
        self.assertEqual((first["rule"], first["uses"]), ("Replacement text.", 0))

    def review_followup(self, path):
        from verrun.intake import register

        key, created = register(self.root, load_config(self.config), f"Update {path}", "docs", "P2", [])
        self.assertTrue(created)
        cfg = load_config(self.config)
        load_tasks(self.root, cfg)
        task = cfg["tasks"][key]
        state = State(self.directory.parent / key, task, "fast")
        state.data.update(stage="REFINED", refinement={
            "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green",
            "title": task["title"], "paths": [], "test_files": [], "findings": [], "implementation_files": [path]})
        flow = Workflow(self.root, cfg, task, state, self.reviewer, None)
        flow.prepare()
        self.assertEqual(flow.data["approvals"], {})
        flow.approve("baseline", lambda *_: True)
        resumed = Workflow(self.root, cfg, task, State(state.directory, task), self.reviewer, None)
        resumed.prepare()
        resumed.invoke("final-review", "code_reviewer", edited=True)
        resumed.collect_runs()
        return resumed.data["runs"][0]

    def test_only_confirmed_guidance_reaches_a_related_followup_after_resume(self):
        first = self.completed()
        self.assertEqual(first.data["learning_candidates"][0]["status"], "pending")
        self.assertFalse(self.file.exists())
        self.approve("yes")
        related = self.review_followup("README.md")
        self.assertIn(CANDIDATE["rule"], self.reviewer.prompts[-1])
        self.assertEqual(list(related["lessons"]), ["L001"])
        unrelated = self.review_followup("docs/guide.md")
        self.assertNotIn(CANDIDATE["rule"], self.reviewer.prompts[-1])
        self.assertNotIn("lessons", unrelated)
        self.assertEqual(len(self.reviewer.prompts), 3)

    def test_both_reviews_filter_duplicate_rules_and_conflicting_titles_before_one_diff(self):
        lessons.record_lesson(self.root, task_id="F030", title="Other wording", roles=["developer"],
                              rule=CANDIDATE["rule"].upper().replace(" ", "  "))
        lessons.record_lesson(self.root, task_id="F030", title="Use examples", roles=["developer"],
                              paths=["README.md"], rule="Show two totals.")
        flow = self.completed()
        flow.keep_learning([{"title": "USE   EXAMPLES", "rule": "Avoid showing any totals."}])
        flow.state.save()
        before = self.file.read_bytes()
        self.assertEqual(self.auto_result(flow, "y"), [])
        self.assertEqual(self.approve("y"), [])
        self.assertEqual(self.file.read_bytes(), before)
        self.assertTrue(all(item["status"] == "pending" for item in self.flow().data["learning_candidates"]))

    def test_disjoint_advice_is_allowed_and_a_duplicate_cannot_hide_a_new_proposal(self):
        lessons.record_lesson(self.root, task_id="F030", title="Examples", roles=["developer"],
                              paths=["samples/"], rule="Use the CLI in shell samples.")
        flow = self.completed()
        flow.keep_learning([{"title": "Examples again", "rule": "Use the CLI in shell samples."}])
        flow.state.save()
        offer, diff = self.approve("n", "y")
        self.assertIn("L001", offer)
        self.assertNotIn("retired", diff)
        self.assertIn(CANDIDATE["rule"], diff)
        self.assertNotIn("Examples again", diff)
        self.assertEqual(len(lessons.load_lessons(self.root)), 2)

    def test_restoring_retired_guidance_requires_an_explicit_review(self):
        old = self.add("Examples", ["developer"], ["README.md"], rule=CANDIDATE["rule"])
        lessons.retire_lesson(self.root, old["id"])
        flow = self.completed()
        self.assertEqual(self.auto_result(flow), [])
        (diff,) = self.approve("yes")
        self.assertIn(CANDIDATE["rule"], diff)
        retired, current = lessons.load_lessons(self.root)
        self.assertEqual((retired["status"], current["status"]), ("retired", "active"))
        self.assertEqual(current["task_id"], KEY)

    def test_missing_paths_can_be_retired_early_only_in_the_confirmed_diff(self):
        for path in ("old/removed.py", "docs/"):
            lessons.record_lesson(self.root, task_id="F030", title=path, roles=["developer"],
                                  paths=[path], rule=f"Use the examples in {path}.")
        flow = self.completed()
        before = self.file.read_bytes()
        (inline,) = self.auto_result(flow, "n")
        self.assertNotIn("retired", inline)
        offer, diff = self.approve("y", "n")
        self.assertIn("L001", offer)
        self.assertIn("L002", offer)
        self.assertEqual(diff.count('+status = "retired"'), 2)
        self.assertIn(CANDIDATE["rule"], diff)
        self.assertEqual(self.file.read_bytes(), before)
        self.approve("y", "y")
        self.assertEqual([item["status"] for item in lessons.load_lessons(self.root)],
                         ["retired", "retired", "active"])
        self.assertEqual(self.approve(), [])

    def test_old_review_cannot_retire_new_changed_or_recently_used_rules(self):
        for name in ("Rewritten", "Reused"):
            self.add(name, ["developer"], ["old/"])
        self.completed()
        entries = lessons.load_lessons(self.root)
        entries[0]["rule"] = "A different rule."
        entries[1]["uses"] += 1
        lessons.save_lessons(self.root, entries)
        self.add("Later", ["developer"], ["other/"])
        (diff,) = self.approve("y")
        self.assertIn(CANDIDATE["rule"], diff)
        self.assertNotIn("retired", diff)

    def test_unsafe_file_and_untrusted_proposals_cannot_publish_or_enter_a_prompt(self):
        unsafe = self.root / "unrelated"
        unsafe.write_text("untouched\n")
        self.file.symlink_to(unsafe)
        with self.assertRaises(Blocked):
            self.flow().prepare()
        self.file.unlink()
        flow = self.completed()
        flow.data["learning_candidates"][0]["rule"] = "sk-" + "x" * 30
        flow.state.save()
        with self.assertRaisesRegex(Blocked, "Credential"):
            self.approve()
        self.assertFalse(self.file.exists())
        self.assertEqual(unsafe.read_text(), "untouched\n")


if __name__ == "__main__":
    unittest.main()
