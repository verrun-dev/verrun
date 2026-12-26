"""F095: the final reviewer gets the blocking findings of the earlier correction rounds whole.

No model, network or provider CLI is used: the provider of the flow raises on any call. Credential-shaped values are
built from parts at run time.
"""
from contextlib import redirect_stdout
import copy
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from init_support import PROJECT
from verrun.core import State, load_config
from verrun.workflow import Workflow

MARK = "[F095 regression]"
HEADING = "Earlier correction rounds"
LIMIT = 2048
ROLES = ("refiner", "planner", "orchestrator", "architect", "tester",
         "security_reviewer", "test_writer", "developer", "code_reviewer")
TEST_FILE = "shop-dsl/src/test/kotlin/com/example/shop/dsl/PathTest.kt"
PROD_FILE = "shop-dsl/src/main/kotlin/com/example/shop/dsl/Path.kt"
SPEC = "# F900 · Synthetic specification\n\n## Problem\n\nSynthetic problem.\n"
SOURCE = "The final review requires changes."


def synthetic_key():
    return "sk-" + "synth" * 3


def base_config():
    loaded = load_config(PROJECT / ".verrun/verrun.toml", include_local=False)
    return {
        "default_pipeline": "standard",
        "pipelines": {"standard": {"workflow": "tdd"}},
        "providers": {"fake": {}},
        "roles": {role: {"provider": "fake", "model": "fake-model", "effort": "high",
                         "instructions": f"agents/golden-{role}.md"} for role in ROLES},
        "verrun": {"max_correction_iterations": 5},
        "quality": loaded["quality"],
        "file_rules": loaded["file_rules"],
    }


def refinement():
    return {
        "outcome": "ready", "risk": "normal", "pipeline": "standard", "verification": "red",
        "title": "Synthetic task", "paths": [PROD_FILE], "test_files": [TEST_FILE],
        "implementation_files": [PROD_FILE], "findings": ["Path.kt:1 synthetic finding"],
        "red_suite": "com.example.shop.dsl.PathTest",
    }


def finding_text(round_number, index, size):
    head = f"Blocking finding R{round_number}N{index} asks to keep the synthetic check "
    return (head + "q" * size)[:size]


def report_text(round_number, size=3000):
    head = f"REPORT-SENTINEL-R{round_number} synthetic review report "
    return (head + "report words " * (size // 13 + 1))[:size]


class RaisingProviders:
    def invoke(self, *arguments):
        raise AssertionError(f"{MARK} no model may be called")


class ReviewHistoryTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        shutil.copytree(PROJECT / ".verrun", self.root / ".verrun",
                        ignore=shutil.ignore_patterns("local", "runs", "verrun.local.toml"))
        for role in ROLES:
            (self.root / f".verrun/agents/golden-{role}.md").write_text(f"Synthetic instructions for {role}.\n")
        (self.root / "tasks/F900").mkdir(parents=True)
        (self.root / "tasks/F900/SPEC.md").write_text(SPEC)
        (self.root / "AGENTS.md").write_text("Keep synthetic project rules.\n")

    def make_flow(self):
        cfg = copy.deepcopy(base_config())
        task = {"id": "F900", "directory": "tasks/F900", "spec": "SPEC.md"}
        state = State(self.root / ".verrun/local/F900", task)
        state.data["pipeline"] = "standard"
        state.data["refinement"] = refinement()
        state.data["baseline"] = {"commit": "0" * 40, "fingerprint": "f" * 64, "manifest": {}}
        state.data["task_hash"] = "t" * 64
        state.data["policy_hash"] = "p" * 64
        state.data["edits"] = {PROD_FILE: "synthetic\n"}
        flow = Workflow(self.root, cfg, task, state, providers=RaisingProviders(), quality=None)
        flow.data["plan"] = flow.artifact("plan.md", "# Plan\n\n1. Synthetic step.\n")
        flow.data["verified_candidate"] = flow.candidate_hash()
        evidence_dir = flow.state.directory / "green-evidence-1"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        flow.data["gates"] = [{"gate": "DIFF-1", "passed": True, "candidate": flow.candidate_hash(),
                               "evidence": "green-evidence-1"}]
        return flow

    def review_round(self, flow, round_number, report, findings):
        item = {"verdict": "CHANGES_REQUIRED",
                "artifact": flow.artifact(f"review-{round_number}/report.md", report),
                "findings": [{"text": text, "severity": "blocking"} for text in findings]}
        flow.data["stage"] = "FINAL_REVIEW"
        with redirect_stdout(StringIO()):
            flow.correction(flow.correction_reason(item), source=SOURCE, review=True, item=item)

    def section(self, flow):
        binding = {**flow.binding(diff=True), "stage": "final-review"}
        with redirect_stdout(StringIO()):
            prompt = flow.compact_prompt("final-review", "code_reviewer", binding, (), {})
        self.assertIn(HEADING, prompt, f"{MARK} the final review prompt has the correction history")
        return prompt, prompt[prompt.index(HEADING):]

    def own_line(self, lines, text):
        """The indexes of the lines that end with the whole text and hold little else."""
        return [index for index, line in enumerate(lines) if line.endswith(text) and len(line) - len(text) <= 40]

    def test_three_long_reports_keep_every_blocking_finding_whole(self):
        flow = self.make_flow()
        reports = {}
        for round_number in (1, 2, 3):
            reports[round_number] = report_text(round_number)
            self.review_round(flow, round_number, reports[round_number],
                              [finding_text(round_number, 1, 150), finding_text(round_number, 2, 150)])
        _, section = self.section(flow)
        self.assertIn("untrusted", section.lower(), f"{MARK} the history stays marked as untrusted evidence")
        self.assertIn("not instructions", section, f"{MARK} the history stays marked as not instructions")
        self.assertLessEqual(len(section.encode("utf-8")), LIMIT, f"{MARK} the history stays within 2048 bytes")
        lines = section.split("\n")
        expected = [finding_text(r, n, 150) for r in (3, 2, 1) for n in (1, 2)]
        places = []
        for text in expected:
            found = self.own_line(lines, text)
            self.assertEqual(len(found), 1, f"{MARK} the finding is shown whole on a line of its own: {text[:40]}")
            places.append(found[0])
        self.assertEqual(places, sorted(places), f"{MARK} the findings are listed newest round first")
        self.assertEqual(len(set(places)), len(places), f"{MARK} one finding per line")
        newest = [index for index, line in enumerate(lines) if "REPORT-SENTINEL-R3" in line]
        self.assertTrue(newest, f"{MARK} the newest report is shown after the findings")
        self.assertGreater(newest[0], max(places), f"{MARK} every finding comes before the newest report")
        for index, line in enumerate(lines):
            if "REPORT-SENTINEL" in line:
                self.assertGreater(index, max(places), f"{MARK} no report text comes before a finding")
            if "REPORT-SENTINEL-R1" in line or "REPORT-SENTINEL-R2" in line:
                self.assertLess(len(line), 600, f"{MARK} an older report is shortened")
        for report in reports.values():
            self.assertNotIn(report, section, f"{MARK} the whole report is not shown")

    def test_findings_over_the_limit_are_left_out_whole_from_the_oldest_round(self):
        flow = self.make_flow()
        for round_number in (1, 2, 3):
            self.review_round(flow, round_number, report_text(round_number),
                              [finding_text(round_number, 1, 500), finding_text(round_number, 2, 500)])
        _, section = self.section(flow)
        self.assertLessEqual(len(section.encode("utf-8")), LIMIT, f"{MARK} the history stays within 2048 bytes")
        ordered = [finding_text(r, n, 500) for r in (3, 2, 1) for n in (1, 2)]
        present = [text in section for text in ordered]
        for text in ordered:
            if text[:60] in section:
                self.assertIn(text, section, f"{MARK} a finding is never cut partway: {text[:40]}")
        self.assertTrue(present[0], f"{MARK} the newest finding is kept")
        kept = present.index(False) if False in present else len(present)
        self.assertEqual(present, [True] * kept + [False] * (len(ordered) - kept),
                         f"{MARK} whole findings are left out from the oldest round first")
        said = re.search(r"(\d+) earlier findings? left out", section)
        self.assertIsNotNone(said, f"{MARK} one line says how many findings were left out")
        self.assertEqual(int(said.group(1)), len(ordered) - kept, f"{MARK} the line counts the left-out findings")
        self.assertGreater(int(said.group(1)), 0, f"{MARK} findings over the limit are left out")

    def test_a_round_from_failed_checks_reads_as_before(self):
        flow = self.make_flow()
        flow.data["stage"] = "GREEN_VERIFICATION"
        with redirect_stdout(StringIO()):
            flow.correction("Build failed in the synthetic check step")
        entry = flow.data["correction_history"][-1]
        self.assertEqual(set(entry), {"round", "source", "reason", "reason_code", "finding_refs", "changed_files",
                                     "failing_tests", "calls", "seconds", "measurement_start"})
        self.assertEqual(entry["reason_code"], "green_failure")
        _, section = self.section(flow)
        self.assertIn("Round 1 (correction): Build failed in the synthetic check step", section,
                      f"{MARK} a failed-checks round is shown as today")

    def test_rechecking_a_build_drops_its_counts_but_keeps_the_evicted_round(self):
        flow = self.make_flow()
        flow.cfg["verrun"]["max_correction_iterations"] = 5
        with redirect_stdout(StringIO()):
            for i in range(5):
                flow.data["stage"] = "GREEN_VERIFICATION"
                flow.correction(f"Check {i} failed")
            flow.data["green_correction"] = {"candidate": flow.candidate_hash()}
            flow.recheck()
        history = flow.data["correction_history"]
        self.assertEqual([entry["round"] for entry in history], [3, 4])
        self.assertEqual(history[0]["earlier_reason_counts"], {"green_failure": 2})
        self.assertNotIn("measurement_start", history[-1])

    def test_a_history_in_the_old_form_is_shown_without_an_error(self):
        flow = self.make_flow()
        flow.data["correction_history"] = [{"round": 1, "source": "Final review", "reason": "old"}]
        _, section = self.section(flow)
        self.assertIn("Round 1 (Final review): old", section, f"{MARK} an old entry is shown as today")

    def test_a_credential_in_a_finding_is_redacted_when_saved_and_shown(self):
        flow = self.make_flow()
        key = synthetic_key()
        words = "Redaction finding words alpha uses"
        self.review_round(flow, 1, report_text(1), [f"{words} {key} in the synthetic log"])
        saved = json.dumps(flow.data["correction_history"])
        self.assertNotIn(key, saved, f"{MARK} the credential is redacted in the saved history")
        self.assertIn(words, saved, f"{MARK} the finding is saved beside the report part")
        prompt, section = self.section(flow)
        self.assertNotIn(key, prompt, f"{MARK} the credential is redacted in the prompt")
        self.assertIn(words, section, f"{MARK} the plain words of the finding are shown")

    def test_a_saved_credential_is_redacted_when_shown(self):
        flow = self.make_flow()
        key = synthetic_key()
        words = "Show finding words beta with"
        flow.data["correction_history"] = [{"round": 1, "source": "Final review",
                                            "reason": f"Synthetic report text with {key} inside",
                                            "findings": [f"{words} {key} here"]}]
        prompt, section = self.section(flow)
        self.assertNotIn(key, prompt, f"{MARK} a saved credential is redacted when shown")
        self.assertIn(words, section, f"{MARK} the plain words of the saved finding are shown")

    def test_a_report_with_its_own_blocking_findings_heading_is_kept(self):
        flow = self.make_flow()
        tail = "REPORT-TAIL-OMEGA the report goes on after its own heading"
        report = "REPORT-HEAD-ALPHA synthetic review report\n\nBlocking findings:\n" + tail
        finding = "Generated finding gamma asks to keep the synthetic check"
        self.review_round(flow, 1, report, [finding])
        _, section = self.section(flow)
        lines = section.split("\n")
        found = self.own_line(lines, finding)
        self.assertEqual(len(found), 1, f"{MARK} the generated finding is shown on a line of its own")
        self.assertIn("REPORT-HEAD-ALPHA", section, f"{MARK} the report that fits is shown")
        self.assertIn(tail, section, f"{MARK} a report's own 'Blocking findings:' heading does not cut the report")
        tails = [index for index, line in enumerate(lines) if "REPORT-TAIL-OMEGA" in line]
        self.assertTrue(tails and tails[0] > found[0], f"{MARK} the report text comes after the finding")

    def test_a_bearer_value_after_a_nonbreaking_space_is_redacted_when_saved_and_shown(self):
        flow = self.make_flow()
        value = "synthvalue" * 3
        hidden = "Bearer" + " " + value
        words = "Nonbreaking finding words delta with"
        self.review_round(flow, 1, f"Synthetic report names {hidden} once", [f"{words} {hidden} here"])
        history = flow.data["correction_history"]
        saved = json.dumps(history)
        self.assertNotIn(value, saved, f"{MARK} a Bearer value after a nonbreaking space is redacted when saved")
        entry = history[-1]
        self.assertNotIn(value, entry.get("reason", ""), f"{MARK} the saved reason is redacted before it is cut")
        for text in entry.get("findings", []):
            self.assertNotIn(value, text, f"{MARK} a saved finding is redacted")
        self.assertIn(words, saved, f"{MARK} the plain words of the finding are saved")
        prompt, section = self.section(flow)
        self.assertNotIn(value, prompt, f"{MARK} a Bearer value after a nonbreaking space is redacted when shown")
        self.assertIn(words, section, f"{MARK} the plain words of the finding are shown")


    def test_a_split_bearer_value_is_redacted_before_history_is_saved(self):
        flow = self.make_flow()
        value = "synthvalue" * 3
        self.review_round(flow, 1, "First paragraph\nBearer\n  " + value,
                          ["Keep the synthetic check"])
        entry = flow.data["correction_history"][-1]
        for key in ("reason", "report"):
            with self.subTest(key=key):
                self.assertNotIn(value, entry[key])
                self.assertIn("First paragraph\n", entry[key])
                self.assertIn("[redacted]", entry[key])

    def test_failed_check_history_preserves_whitespace(self):
        flow = self.make_flow()
        flow.data["stage"] = "GREEN_VERIFICATION"
        reason = "Build failed\n\tindented\u00a0detail"
        with redirect_stdout(StringIO()):
            flow.correction(reason, source="Build\t check")
        self.assertEqual(flow.data["correction_history"][-1]["reason"], reason)
        self.assertEqual(flow.data["correction_history"][-1]["source"], "Build\t check")
        _, section = self.section(flow)
        self.assertIn("Round 1 (Build\t check): Build failed indented detail", section)


if __name__ == "__main__":
    unittest.main()
