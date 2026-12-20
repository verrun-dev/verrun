"""F086: a plan review finding may say where it comes from. When every blocking finding of a round is a decision
only the owner can make, or when a reviewer repeats a blocking text on an identical plan, the task stops for the owner
before any consolidation is called or counted, and before the plan revision limit stop.

The workflow runs with the fake agents and gates of test_finding_edits (test_mixed_findings, test_resilience,
test_intake): no model, network or provider CLI is used. Every plan, report and finding is synthetic.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_finding_edits import LIMIT_PHRASES, OTHER, PROD, PROMPTS, TEST, EditsFixture, finding
from verrun.core import Blocked
from verrun.rules import findings_digest, findings_schema, shown_finding, validate_findings
from verrun.workflow import REREVIEW_EARLIER

MARK = "[F086 regression]"
ORIGIN_NAMES = ("introduced", "missed", "unresolved", "decision")
FIRST_A = "Step 2 must name the encoder it calls"
FIRST_B = "Add a case for an empty path"
DECIDE_C = "The request asks for free text where the strict output schema allows none"
DECIDE_D = "The specification leaves open whether a trailing slash is kept"
OPEN_D = "The case for a trailing slash is still missing"
REPEATED = "Step 3 contradicts the strict output schema"


def decided(text, origin="decision"):
    return finding(text, origin=origin)


class OriginFixture(EditsFixture):
    def step(self, flow, stop=None):
        """The error the step stopped with, or None. Any error is returned, so the assertions judge its type."""
        try:
            with redirect_stdout(StringIO()):
                flow.advance(stop=stop)
        except Exception as error:
            return error
        return None

    def planned_flow(self, **rounds):
        """A refined task with an approved baseline; per role, one findings list per plan review round."""
        self.planned = {role: [list(found) for found in found_rounds] for role, found_rounds in rounds.items()}
        with redirect_stdout(StringIO()):
            flow = self.base.flow(self.base.register())
            flow.refine()
            self.assertTrue(flow.approve("baseline", self.base.fixture.confirm), "fixture: baseline approved")
        return flow

    def at_changes_required(self, **first):
        flow = self.planned_flow(**{role: [found] for role, found in first.items()})
        error = self.step(flow, "CHANGES_REQUIRED")
        self.assertIsNone(error, f"fixture: the first plan review reaches the consolidation: {error}")
        self.assertEqual(flow.data["stage"], "CHANGES_REQUIRED", "fixture: the consolidation is next")
        return flow

    def revised_once(self, **rounds):
        """The first plan review and its consolidation; the revised plan waits for its rereview."""
        flow = self.planned_flow(**rounds)
        for stop in ("CHANGES_REQUIRED", "PLAN_READY"):
            error = self.step(flow, stop)
            self.assertIsNone(error, f"fixture: round one reaches {stop}: {error}")
        self.assertEqual(flow.data["stage"], "PLAN_READY", "fixture: the revised plan waits for its rereview")
        self.assertEqual(flow.data["plan_revisions"], 1, "fixture: one plan revision")
        self.assertEqual(self.providers.count("consolidate"), 1, "fixture: one consolidation")
        return flow

    def repeated_finding(self):
        """The same blocker remains open under its original ID."""
        inner = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = inner(role, model, prompt, cwd, schema)
            if role == "architect" and result.data["stage"] == "rereview" and "Review round 2." in prompt:
                result.data["previous_findings"] = [{"id": "AR-001", "status": "unresolved",
                                                     "evidence": "Step 3 still contradicts the schema."}]
            return result

        self.providers.invoke = invoke
        return self.revised_once(architect=[[finding(REPEATED)]])

    def next_steps(self, message):
        self.assertIn("refine F001", message, f"{MARK} the next step settles it and refines: {message}")
        self.assertIn("close F001", message, f"{MARK} or closes the task: {message}")
        for phrase in LIMIT_PHRASES:
            self.assertNotIn(phrase, message, f"{MARK} the stop is no limit stop: {message}")
        self.assertNotIn("Invalid review finding", message, f"{MARK} an origin is a valid key: {message}")

    def owner_stop(self, error, *pairs):
        self.assertIsInstance(error, Blocked, f"{MARK} the round stops for the owner: {error!r}")
        message = str(error)
        places = []
        for role, text in pairs:
            shown = f"{role}: {text}"
            self.assertIn(shown, message, f"{MARK} the stop names {shown!r}: {message}")
            places.append(message.find(shown))
        self.assertEqual(places, sorted(places), f"{MARK} the findings follow the reviewer order: {message}")
        self.next_steps(message)
        return message

    def contradiction(self, error, role, text):
        self.assertIsInstance(error, Blocked, f"{MARK} a repeated finding on the same plan stops: {error!r}")
        message = str(error)
        self.assertIn(role, message, f"{MARK} the stop names the reviewer: {message}")
        self.assertIn(text, message, f"{MARK} the stop names the repeated finding: {message}")
        self.assertIn("contradiction", message.lower(), f"{MARK} the stop calls it a contradiction: {message}")
        self.next_steps(message)
        return message

    def same_plan(self, flow):
        earlier = flow.data.get(REREVIEW_EARLIER) or {}
        self.assertEqual((earlier.get("plan") or {}).get("sha256"), flow.data["plan"]["sha256"],
                         "fixture: the plan of the round before is byte for byte the current plan")

    def at_limit(self, flow):
        flow.data["plan_revisions"] = 1 + flow.cfg["verrun"]["max_correction_iterations"]
        flow.state.save()
        return flow


class DecisionStopTest(OriginFixture):
    def decision_stopped(self, flow, stage, *pairs):
        revisions, calls = flow.data["plan_revisions"], self.providers.count("consolidate")
        message = self.owner_stop(self.step(flow), *pairs)
        self.assertEqual(self.providers.count("consolidate"), calls, f"{MARK} no consolidation call is made")
        self.assertEqual(flow.data["plan_revisions"], revisions, f"{MARK} plan_revisions is unchanged")
        self.assertEqual(flow.data["stage"], stage, f"{MARK} the stage is not moved")
        return message

    def rereview_all_decisions(self):
        return self.revised_once(architect=[[finding(FIRST_A)], [decided(DECIDE_C)]],
                                 tester=[[finding(FIRST_B)], [decided(DECIDE_D)]])

    def test_new_decisions_are_invalid_origins_on_rereview(self):
        flow = self.rereview_all_decisions()
        self.assertIn("origin 'introduced' or 'missed'", str(self.step(flow)))
        self.assertEqual(self.providers.count("consolidate"), 1)

    def test_late_decisions_are_refused_even_at_the_plan_revision_limit(self):
        flow = self.at_limit(self.rereview_all_decisions())
        self.assertIn("origin 'introduced' or 'missed'", str(self.step(flow)))
        self.assertEqual(self.providers.count("consolidate"), 1)

    def test_a_first_review_may_give_decisions_and_stops(self):
        flow = self.planned_flow(architect=[[decided(DECIDE_C)]], tester=[[decided(DECIDE_D)]])
        self.decision_stopped(flow, "PLAN_REVIEW", ("architect", DECIDE_C), ("tester", DECIDE_D))
        self.assertIsNone(flow.data.get("consolidation_from"), f"{MARK} no consolidation is prepared")
        self.assertEqual(flow.data["plan_revisions"], 0, f"{MARK} no plan revision is counted")
        self.assertEqual(self.providers.count("consolidate"), 0, f"{MARK} no consolidation call is made")

    def decisions_at_changes_required(self):
        flow = self.at_changes_required(architect=[finding(FIRST_A)])
        flow.data["reviews"]["review"]["architect"]["findings"] = [decided(DECIDE_C)]
        flow.state.save()
        return flow

    def test_the_changes_required_step_stops_before_the_consolidation(self):
        self.decision_stopped(self.decisions_at_changes_required(), "CHANGES_REQUIRED", ("architect", DECIDE_C))
        self.assertEqual(self.providers.count("consolidate"), 0, f"{MARK} no consolidation call is made")

    def test_the_changes_required_step_stops_for_decisions_at_the_limit(self):
        flow = self.at_limit(self.decisions_at_changes_required())
        self.decision_stopped(flow, "CHANGES_REQUIRED", ("architect", DECIDE_C))

    def test_a_decision_with_an_approving_reviewer_stops(self):
        flow = self.planned_flow(architect=[[decided(DECIDE_C)]])
        self.decision_stopped(flow, "PLAN_REVIEW", ("architect", DECIDE_C))


class RevisedAsTodayTest(OriginFixture):
    def revised(self, flow, consolidations, revisions):
        error = self.step(flow)
        self.assertIsNone(error, f"{MARK} the plan is revised as today, not stopped: {error!r}")
        self.assertEqual(self.providers.count("consolidate"), consolidations, f"{MARK} the plan is revised")
        self.assertEqual(flow.data["plan_revisions"], revisions, f"{MARK} the revision is counted")
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED", f"{MARK} the revised plan is approved")

    def test_unresolved_is_not_a_valid_origin_for_a_new_blocker(self):
        flow = self.revised_once(architect=[[finding(FIRST_A)], [decided(DECIDE_C)]],
                                 tester=[[finding(FIRST_B)], [decided(OPEN_D, "unresolved")]])
        self.assertIn("origin 'introduced' or 'missed'", str(self.step(flow)))
        self.assertEqual(self.providers.count("consolidate"), 1)

    def test_a_decision_with_a_rejecting_reviewer_without_findings_is_revised(self):
        flow = self.planned_flow(architect=[[decided(DECIDE_C)]], tester=[[]])
        self.revised(flow, 1, 1)

    def test_a_revised_plan_with_the_same_text_is_revised_again(self):
        # Behaviour that stays: this test may pass before the change.
        inner = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            result = inner(role, model, prompt, cwd, schema)
            if result.data["stage"] == "consolidate":
                result.data["report"] = f"## Plan revision {self.providers.count('consolidate')}\n"
            return result

        self.providers.invoke = invoke
        flow = self.repeated_finding()
        earlier = flow.data.get(REREVIEW_EARLIER) or {}
        self.assertNotEqual((earlier.get("plan") or {}).get("sha256"), flow.data["plan"]["sha256"],
                            "fixture: the consolidation changed the plan")
        self.revised(flow, 2, 2)

    def test_another_reviewers_earlier_text_is_no_contradiction(self):
        # Behaviour that stays: this test may pass before the change.
        flow = self.revised_once(architect=[[finding(REPEATED)]],
                                 tester=[[finding(FIRST_B)], [finding(REPEATED, origin="missed")]])
        self.same_plan(flow)
        self.revised(flow, 2, 2)


class ContradictionStopTest(OriginFixture):
    def test_the_same_text_on_an_identical_plan_stops_as_a_contradiction(self):
        flow = self.repeated_finding()
        self.same_plan(flow)
        self.contradiction(self.step(flow), "architect", REPEATED)
        self.assertEqual(self.providers.count("consolidate"), 1, f"{MARK} no second consolidation call is made")
        self.assertEqual(flow.data["plan_revisions"], 1, f"{MARK} no plan revision is counted")
        self.assertEqual(flow.data["stage"], "PLAN_REVIEW", f"{MARK} the stage is not moved")

    def test_the_changes_required_step_stops_on_a_contradiction(self):
        flow = self.at_changes_required(architect=[finding(FIRST_A)])
        flow.data["reviews"]["review"]["architect"]["findings"] = [finding(REPEATED)]
        flow.data[REREVIEW_EARLIER] = {"plan": dict(flow.data["plan"]), "findings": {"architect": [REPEATED]}}
        flow.state.save()
        self.same_plan(flow)
        revisions = flow.data["plan_revisions"]
        self.contradiction(self.step(flow), "architect", REPEATED)
        self.assertEqual(self.providers.count("consolidate"), 0, f"{MARK} no consolidation call is made")
        self.assertEqual(flow.data["plan_revisions"], revisions, f"{MARK} plan_revisions is unchanged")
        self.assertEqual(flow.data["stage"], "CHANGES_REQUIRED", f"{MARK} the stage is not moved")


class OriginValidationTest(unittest.TestCase):
    def kept(self, items, security=False):
        try:
            return validate_findings(items, security)
        except Blocked as error:
            self.fail(f"{MARK} the finding is accepted: {error}")

    def test_invalid_origins_are_refused(self):
        # Behaviour that stays: an origin outside the enum is refused before and after the change.
        for origin in ("maybe", 3, "", ["decision"], {"origin": "decision"}, True):
            with self.subTest(origin=origin), self.assertRaisesRegex(Blocked, r"^Invalid review finding",
                                                                     msg=f"{MARK} origin {origin!r} is refused"):
                validate_findings([finding(OTHER, origin=origin)])

    def test_each_valid_origin_is_kept(self):
        for origin in ORIGIN_NAMES:
            with self.subTest(origin=origin):
                self.assertEqual(self.kept([finding(OTHER, origin=origin)]),
                                 [{"text": OTHER, "severity": "blocking", "origin": origin}],
                                 f"{MARK} origin {origin} is kept")

    def test_a_null_origin_keeps_the_finding_and_its_digest(self):
        absent = validate_findings([finding(OTHER, [PROD])])
        null = self.kept([finding(OTHER, [PROD], origin=None)])
        self.assertEqual(null, absent, f"{MARK} a null origin is stored like no origin")
        self.assertEqual(findings_digest({"findings": null, "returned_verdict": "CHANGES_REQUIRED"}),
                         findings_digest({"findings": absent, "returned_verdict": "CHANGES_REQUIRED"}),
                         f"{MARK} the digest is unchanged")

    def test_the_kept_form_is_stable(self):
        plain = self.kept([finding(OTHER, [PROD], origin="missed")])
        self.assertEqual(self.kept(plain), plain, f"{MARK} a kept finding with an origin is accepted again")
        secure = self.kept([finding(OTHER, [PROD], origin="introduced", security=True)], True)
        self.assertEqual(list(secure[0]), ["text", "severity", "edits", "origin", "security"],
                         f"{MARK} the origin is stored after edits and before security")
        self.assertEqual(self.kept(secure, True), secure, f"{MARK} and with the security flag")

    def test_the_schema_requires_a_nullable_origin_before_security(self):
        for security in (False, True):
            with self.subTest(security=security):
                items = findings_schema(security)["items"]
                self.assertIn("origin", items["properties"], f"{MARK} the schema has an origin")
                origin = items["properties"]["origin"]
                types = origin.get("type") if isinstance(origin.get("type"), list) else [origin.get("type")]
                self.assertEqual(set(types), {"string", "null"}, f"{MARK} origin is a nullable string")
                self.assertEqual(set(origin.get("enum", [])), {*ORIGIN_NAMES, None}, f"{MARK} the origin enum")
                required = items["required"]
                self.assertIn("origin", required, f"{MARK} the strict schema lists origin as required")
                self.assertGreater(required.index("origin"), required.index("edits"), f"{MARK} origin after edits")
                if security:
                    self.assertLess(required.index("origin"), required.index("security"),
                                    f"{MARK} origin before security")
                    self.assertEqual(required[-1], "security", f"{MARK} security stays last")


class PromptsAndDisplayTest(unittest.TestCase):
    def test_the_plan_review_prompts_ask_for_an_origin(self):
        notes = (PROMPTS / "plan-review-notes.txt").read_text()
        for word in ("origin", *ORIGIN_NAMES):
            self.assertIn(word, notes, f"{MARK} plan-review-notes.txt names {word!r}")
        earlier = (PROMPTS / "rereview-earlier.txt").read_text()
        for word in ("origin", "unresolved", "decision"):
            self.assertIn(word, earlier, f"{MARK} rereview-earlier.txt names {word!r}")

    def test_the_display_shows_the_origin_after_the_text(self):
        item = {"text": OTHER, "severity": "blocking", "origin": "decision", "edits": [PROD, TEST]}
        self.assertEqual(shown_finding(item), f"{OTHER} · origin: decision · edits: {PROD}, {TEST}",
                         f"{MARK} the origin follows the text, then the edits")
        self.assertEqual(shown_finding({"text": OTHER, "severity": "blocking", "origin": "missed"}),
                         f"{OTHER} · origin: missed", f"{MARK} the origin without edits")
        self.assertEqual(shown_finding({"text": OTHER, "severity": "blocking"}), OTHER,
                         f"{MARK} a finding without origin is shown as today")


if __name__ == "__main__":
    unittest.main()
