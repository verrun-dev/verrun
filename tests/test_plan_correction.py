"""A plan outside the approved scope: one decision for the run and the status, in manual and automatic runs.

The table is checked on plain values. The rest is the real CLI with fake agents and fake build checks: what is saved,
which model calls start, what the owner is asked and which command the status gives.
"""
from itertools import product
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_verrun as legacy
from test_auto_run import AutoRun
from test_scope_requests import CREATE, EXTRA
from verrun import main
from verrun.providers import ProcessFailure, SignInRequired
from verrun.workflow import Workflow
from verrun.workflow_steps import plan_correction as pc

NEW = ("new", "bug", "Keep path encoding stable")
PLAN = [{"path": legacy.PROD_PATH, "change": "modify"}, {"path": legacy.TEST_PATH, "change": "add_tests"}]
UNKNOWN = {"path": EXTRA, "change": "create"}
WIDE = PLAN + [UNKNOWN]  # a good plan that also names one file outside the approved scope
ANOTHER = PLAN + [dict(UNKNOWN, path="src/Another.kt")]
REQUEST = dict(verdict="SCOPE_REQUIRED", scope_request=[CREATE], plan_files=[])
REST = ["review", "review", "tests", "implement", "final-review"]


class Decision(unittest.TestCase):
    def test_each_fact_alone_names_its_step(self):
        cases = (
            (pc.PlanFacts(conflict=False), pc.REVIEW),
            (pc.PlanFacts(conflict=True), pc.CORRECT),
            (pc.PlanFacts(conflict=True, next_call="owner"), pc.ASK),
            (pc.PlanFacts(conflict=True, next_call="limit"), pc.RAISE_LIMIT),
            (pc.PlanFacts(conflict=True, unknown_outcome=True, next_call="owner"), pc.CONFIRM),
            (pc.PlanFacts(conflict=True, corrected=True), pc.FRESH_PLAN),
            (pc.PlanFacts(conflict=True, counted=False), pc.NEW_BASELINE),
        )
        for facts, step in cases:
            with self.subTest(facts=facts):
                self.assertEqual(pc.decide(facts), step)

    def test_no_combination_of_facts_starts_a_call_without_authority(self):
        for conflict, counted, saved, corrected, unknown, call in product(
                *[(False, True)] * 5, (None, "owner", "limit")):
            facts = pc.PlanFacts(conflict, counted, saved, corrected, unknown, call)
            step = pc.decide(facts)
            with self.subTest(facts=facts):
                self.assertEqual(step == pc.REVIEW, not conflict, "only a plan within the scope goes to review")
                if step == pc.CORRECT and not saved:
                    self.assertTrue(counted and not corrected and not unknown and call is None)
                if conflict and not saved and (corrected or not counted):
                    self.assertNotIn(step, pc.CORRECTIONS, "the one correction is not made again")

    def test_a_saved_correction_is_read_again_whatever_the_budget_says(self):
        for corrected, unknown, call in product((False, True), (False, True), (None, "owner", "limit")):
            self.assertEqual(pc.decide(pc.PlanFacts(True, saved=True, corrected=corrected, unknown_outcome=unknown,
                                                    next_call=call)), pc.CORRECT)


class PlanCorrection(AutoRun):
    def setUp(self):
        super().setUp()
        self.providers.detail.update(risk="normal", pipeline="standard")
        self.answer = "commit"

    def consented(self, cfg, args):
        self.providers.retry_agent = getattr(args, "retry_agent", False)  # as main.flow_for passes the flag on
        return super().consented(cfg, args)

    def respond(self, *answers, stage="plan"):
        """The planner's answers in order. An exception is a call that started and never gave an answer."""
        original, self.plans = self.providers.invoke, []

        def invoke(role, model, prompt, cwd, schema):
            if prompt.split(" · ", 2)[1] != stage:
                return original(role, model, prompt, cwd, schema)
            answer = answers[len(self.plans)]
            self.plans.append(prompt)
            if isinstance(answer, BaseException):
                self.providers.seen.append((stage, role, model["provider"]))
                raise answer
            result = original(role, model, prompt, cwd, schema)
            result.data.update(answer if isinstance(answer, dict) else {"plan_files": answer})
            return result

        self.providers.invoke = invoke

    def person(self, extra=True, scope="y"):
        self.terminal, self.look, self.models["extra"] = True, scope, extra

    def extra_questions(self):
        return [text for kind, text in self.model_questions if kind == "extra"]

    def scope_questions(self):
        return [text for text in self.questions if "Additional scope" in text]

    def at(self):
        return self.state()["stage"], self.state().get("resume_stage")

    def next(self):
        """The commands of the status and its text, as every client reads them. This project has no saved consent."""
        status, = json.loads(self.ok("status", "F001", "--json"))["tasks"]
        setup, *commands = status["next"]["commands"]
        self.assertEqual(setup, "./verrun setup")
        return commands, status["next"]["text"]

    def delivered(self, *calls):
        self.assertEqual(self.state()["stage"], "COMPLETED")
        self.assertTrue(self.committed())
        self.assertEqual(self.stages(), ["refine", *calls, *REST])
        self.assertEqual(set(self.state()["reviews"]["review"]), {"architect", "tester"})

    def started_unattended(self):
        """The same task taken to its plan by hand, with nobody at the terminal."""
        self.ok(*NEW)
        self.ok("refine", "F001")
        self.ok("approve", "F001")
        return self.auto("run", "F001", "--non-interactive")

    def stuck(self):
        """The task as the engine before this change left it: a manual run saved the plan before it checked it."""
        self.person()
        with patch("verrun.plan_scope.repair", side_effect=lambda flow, item, *_: item):
            code, output = self.auto(*NEW)
        self.assertEqual((code, self.at()), (1, ("BLOCKED", "PLAN_READY")), output)
        self.assertEqual(self.stages(), ["refine", "plan"])

    # A file the plan does not need

    def test_a_manual_run_asks_for_one_call_and_corrects_the_plan(self):
        self.respond(WIDE, PLAN)
        self.person()
        code, output = self.auto(*NEW)
        self.assertEqual(code, 0, output)
        self.delivered("plan", "plan")
        question, = self.extra_questions()
        self.assertIn(EXTRA, question)
        self.assertEqual(self.scope_questions(), [])
        self.assertEqual(self.state()["extra_calls_by"], {"automatic": 0, "owner": 1})
        self.assertNotIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertEqual(self.state()["plan_files"]["files"], PLAN)

    def test_a_no_keeps_the_plan_and_the_next_resume_asks_again(self):
        self.respond(WIDE, PLAN)
        self.person(extra=False)
        self.auto(*NEW)
        self.assertEqual(self.at(), ("PAUSED", "PLANNING"))
        self.assertEqual(self.stages(), ["refine", "plan"])
        self.assertNotIn("plan_scope_repair", self.state())
        self.assertIn("baseline", self.state()["approvals"])
        self.assertEqual(self.next()[0], ["./verrun resume F001"])
        self.person(extra=True)
        self.ok("resume", "F001")
        self.delivered("plan", "plan")

    def test_an_unattended_manual_run_pauses_and_an_automatic_resume_goes_on(self):
        self.respond(WIDE, PLAN)
        self.started_unattended()
        self.assertEqual(self.at(), ("PAUSED", "PLANNING"))
        self.assertIn(EXTRA, self.state()["events"][-1]["note"])
        asked = len(self.questions)
        self.ok("resume", "F001", "--auto")
        self.delivered("plan", "plan")
        self.assertEqual(len(self.questions), asked, "the automatic run asks nobody")

    def test_a_revised_plan_is_corrected_the_same_way(self):
        self.providers.forced_verdicts["review"] = "CHANGES_REQUIRED"
        self.respond(WIDE, PLAN, stage="consolidate")
        self.person()
        self.ok(*NEW)
        self.assertEqual(self.stages()[4:8], ["consolidate", "consolidate", "rereview", "rereview"])
        self.assertEqual(self.state()["plan_revisions"], 1)
        self.assertIn(EXTRA, self.extra_questions()[-1])
        self.assertTrue(self.committed())

    def test_a_plan_without_a_declaration_is_corrected_too(self):
        self.respond({"plan_files": None, "report": f"1. {legacy.PROD_PATH}: the fix.\n2. Create {EXTRA}.\n"}, PLAN)
        self.person()
        self.ok(*NEW)
        self.delivered("plan", "plan")
        self.assertIn(EXTRA, self.extra_questions()[0])

    def test_a_wrong_operation_on_an_approved_file_still_asks_nothing_of_a_person(self):
        self.respond([dict(PLAN[0], change="create"), PLAN[1]])
        self.person()
        self.ok(*NEW)
        self.delivered("plan")
        self.assertEqual(self.extra_questions(), [])

    # A task an earlier engine left at the saved plan

    def test_a_stuck_task_goes_on_with_a_plain_resume_and_the_status_says_so(self):
        self.respond(WIDE, PLAN)
        self.stuck()
        commands, text = self.next()
        self.assertEqual(commands, ["./verrun resume F001"])
        self.assertNotIn("baseline", text)
        self.ok("resume", "F001")
        self.delivered("plan", "plan")
        self.assertEqual(len(self.extra_questions()), 1)

    def test_a_stuck_task_goes_on_automatically(self):
        self.respond(WIDE, PLAN)
        self.stuck()
        self.terminal = False
        self.ok("resume", "F001", "--auto")
        self.delivered("plan", "plan")
        self.assertEqual(self.extra_questions(), [])

    def test_a_stuck_task_gets_the_fresh_plan_that_retry_agent_asks_for(self):
        self.respond(WIDE, PLAN)
        self.stuck()
        self.ok("resume", "F001", "--retry-agent")
        self.delivered("plan", "plan")
        self.assertNotIn("Rejected draft", self.plans[1])

    def test_a_no_to_a_stuck_task_keeps_its_plan(self):
        self.respond(WIDE, PLAN)
        self.stuck()
        self.person(extra=False)
        self.auto("resume", "F001")
        self.assertEqual(self.at(), ("PAUSED", "PLANNING"))
        self.assertEqual(self.stages(), ["refine", "plan"])
        self.person()
        self.ok("resume", "F001")
        self.delivered("plan", "plan")

    # A file the plan does need

    def test_a_manual_run_asks_once_about_the_file_the_planner_needs(self):
        self.respond(WIDE, REQUEST, WIDE)
        self.person()
        self.ok(*NEW)
        self.delivered("plan", "plan", "plan")
        question, = self.scope_questions()
        self.assertIn(EXTRA, question)
        self.assertIn(CREATE["reason"], question)
        self.assertIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertEqual(len(self.state()["scope_extensions"]), 1)

    def test_a_no_to_the_file_keeps_the_work_and_is_not_asked_again(self):
        self.respond(WIDE, REQUEST)
        self.person(scope="n")
        self.auto(*NEW)
        self.assertEqual(self.at(), ("PAUSED", "PLANNING"))
        self.assertEqual(self.stages(), ["refine", "plan", "plan"])
        self.assertNotIn(EXTRA, self.state()["refinement"]["implementation_files"])
        self.assertIn("baseline", self.state()["approvals"])
        self.auto("resume", "F001")
        self.assertEqual(len(self.scope_questions()), 1)
        self.assertEqual(self.stages(), ["refine", "plan", "plan"])

    # A refusal, an interruption or a used correction

    def test_sign_in_or_quota_refused_before_the_call_leaves_the_correction(self):
        for refusal in (lambda name: SignInRequired(name), lambda name: ProcessFailure("quota", name)):
            with self.subTest(refusal=refusal("codex")):
                self.tearDown()
                self.setUp()
                self.respond(WIDE, PLAN)

                def ready(model, cwd):
                    if len(self.plans) == 1:
                        raise refusal(model["provider"])

                self.providers.ready = ready
                self.person()
                self.auto(*NEW)
                self.assertEqual(self.at(), ("BLOCKED", "PLANNING"))
                self.assertEqual(self.stages(), ["refine", "plan"])
                self.assertEqual(self.extra_questions(), [], "nobody is asked for a call that cannot start")
                self.providers.ready = None
                self.ok("resume", "F001")
                self.delivered("plan", "plan")

    def test_quota_refused_in_the_call_does_not_use_up_the_correction(self):
        self.respond(WIDE, ProcessFailure("quota", "planner"), PLAN)
        code, output = self.auto(*NEW, "--auto")
        self.assertEqual((code, self.at()), (main.STOPPED, ("BLOCKED", "PLANNING")), output)
        self.ok("resume", "F001", "--auto")
        self.delivered("plan", "plan", "plan")
        self.assertEqual(self.state()["model_calls"]["started"]["plan"], 3, "the refused call still counts")

    def test_an_interrupted_correction_waits_for_a_person_and_is_never_repeated_alone(self):
        self.respond(WIDE, KeyboardInterrupt(), PLAN)
        self.auto(*NEW, "--auto")
        for _ in range(2):
            code, output = self.auto("resume", "F001", "--auto")
            self.assertEqual((code, self.at()), (main.STOPPED, ("PAUSED", "PLANNING")), output)
            self.assertEqual(self.state()["events"][-1]["code"], "unknown_outcome")
            self.assertEqual(self.stages(), ["refine", "plan", "plan"])
        self.person()
        self.ok("resume", "F001", "--auto")
        self.delivered("plan", "plan", "plan")

    def test_an_answered_correction_is_not_bought_twice_after_an_interruption(self):
        self.respond(WIDE, PLAN)
        set_plan, stops = Workflow.set_plan, []

        def interrupted(flow, item):
            if not stops:
                stops.append(item)
                raise KeyboardInterrupt
            set_plan(flow, item)

        self.person()
        with patch.object(Workflow, "set_plan", interrupted):
            self.auto(*NEW)
            self.assertEqual(self.at(), ("PAUSED", "PLANNING"))
            self.ok("resume", "F001")
        self.delivered("plan", "plan")
        self.assertEqual(len(self.extra_questions()), 1)

    def test_the_same_conflict_again_stops_with_one_way_on(self):
        self.respond(WIDE, WIDE, PLAN)
        self.person()
        code, output = self.auto(*NEW)
        self.assertEqual((code, self.at()), (1, ("BLOCKED", "PLANNING")), output)
        self.assertIn("No review was started", output)
        for flags in ((), ("--auto",)):
            self.auto("resume", "F001", *flags)
            self.assertEqual(self.stages(), ["refine", "plan", "plan"], "the answered correction is read again")
        self.assertEqual(self.next()[0], ["./verrun resume F001 --retry-agent"])
        self.ok("resume", "F001", "--retry-agent")
        self.delivered("plan", "plan", "plan")
        self.assertNotIn(EXTRA, self.state()["refinement"]["implementation_files"])

    # What tells one plan from another: the text of the plan together with the files it declares

    def test_a_fresh_plan_is_told_from_the_corrected_one_by_the_files_it_declares(self):
        for flags in (("--retry-agent",), ("--retry-agent", "--auto")):
            with self.subTest(flags=flags):
                self.tearDown()
                self.setUp()
                self.respond(WIDE, WIDE, ANOTHER, PLAN)  # every answer has the same report text
                self.person()
                self.auto(*NEW)
                self.assertEqual(self.at(), ("BLOCKED", "PLANNING"))
                self.ok("resume", "F001", *flags)
                self.delivered("plan", "plan", "plan", "plan")
                self.assertIn("src/Another.kt", self.plans[3], "the correction is asked for the new plan")

    def test_the_same_plan_again_never_gets_another_correction(self):
        for flags in (("--retry-agent",), ("--retry-agent", "--auto")):
            with self.subTest(flags=flags):
                self.tearDown()
                self.setUp()
                self.respond(WIDE, WIDE, WIDE[::-1], ANOTHER, ANOTHER, WIDE, PLAN)
                self.person()
                self.auto(*NEW)
                # The same plan, then another one with its own correction, then the first plan once more.
                for plans in (3, 5, 6):
                    self.auto("resume", "F001", *flags)
                    self.assertEqual((self.at(), len(self.plans)), (("BLOCKED", "PLANNING"), plans))
                    self.assertEqual(self.next()[0], ["./verrun resume F001 --retry-agent"])
                    self.auto("resume", "F001", *flags[1:])
                    self.assertEqual(len(self.plans), plans, "an answer read again is the same plan")
                self.ok("resume", "F001", *flags)
                self.delivered(*["plan"] * 7)

    def test_a_correction_without_a_declaration_has_the_same_way_on(self):
        self.respond(WIDE, {"plan_files": None}, PLAN)
        self.person()
        self.auto(*NEW)
        self.assertEqual(self.at(), ("BLOCKED", "PLANNING"))
        self.assertEqual(self.next()[0], ["./verrun resume F001 --retry-agent"])

    def test_a_limit_without_room_names_the_total_and_not_a_new_baseline(self):
        self.respond(WIDE, PLAN)
        code, output = self.auto(*NEW, "--auto", "--max-calls", "7")
        self.assertEqual((code, self.at()), (main.STOPPED, ("PAUSED", "PLANNING")), output)
        self.assertEqual(self.stages(), ["refine", "plan"])
        commands, text = self.next()
        self.assertEqual(commands, ["./verrun resume F001 --auto --max-calls N"])
        self.assertIn("at least 8 calls", text)
        self.ok("resume", "F001", "--auto", "--max-calls", "8")
        self.delivered("plan", "plan")


if __name__ == "__main__":
    unittest.main()
