"""After a quota stop, the next step respects the review independence of the task's pipeline.

With independence "provider" (also the default when the key is absent) another provider would break
cross-provider review, so views.following never offers resume --provider: it explains why, offers status and
names the known reset of the provider that ran out. With independence "session" other providers are still
offered, but only those workflow.require_quota would let through. Everything is synthetic: result.json files
in a temporary local directory, a flow built by hand and a patched clock. No process is started, nothing is
printed and neither the flow nor the files change.
"""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import views, workflow
from verrun.providers import ProcessFailure

NOW = 1_800_000_000
EARLIER, STOPPED = "2027-01-15T07:00:00Z", "2027-01-15T07:45:00Z"
STAGES = ("IMPLEMENTATION", "REFINING")
NO_PROCESS = AssertionError("advice must not start a process")


class ProviderAdvice(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.local = Path(folder.name)
        self.spent = {"provider": "claude", "failure_kind": "quota", "finished_at": STOPPED}
        self.save("F001/red-1", self.spent)

    def save(self, folder, record):
        path = self.local / folder / "result.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record))

    def report(self, folder, provider, resets_at, finished_at=EARLIER):
        self.save(folder, {"provider": provider, "finished_at": finished_at,
                           "quota": {"status": "rejected", "resets_at": resets_at, "windows": {}, "overage": None}})

    def flow(self, pipeline, resume_stage, providers=("claude", "codex")):
        return SimpleNamespace(
            state=SimpleNamespace(directory=self.local / "F001"),
            pipeline="standard",
            cfg={"providers": {name: {} for name in providers}, "pipelines": {"standard": dict(pipeline)}},
            task={"id": "F001"},
            data={"stage": "BLOCKED", "resume_stage": resume_stage, "runs": [dict(self.spent)],
                  "events": [{"from": resume_stage, "to": "BLOCKED", "note": "The writer's call failed: quota"}]})

    def files(self):
        return {str(path): path.read_bytes() for path in sorted(self.local.rglob("*")) if path.is_file()}

    def refused(self, provider):
        with patch("time.time", return_value=NOW):
            try:
                workflow.require_quota(self.local, {"provider": provider})
            except ProcessFailure as failure:
                self.assertEqual(failure.kind, "quota")
                return True
        return False

    def step(self, flow):
        """The advice, after checking that asking for it changed, started and printed nothing."""
        before = copy.deepcopy((flow.data, flow.cfg, flow.task, flow.pipeline)), self.files()
        out, err = io.StringIO(), io.StringIO()
        with (patch("time.time", return_value=NOW), patch("subprocess.Popen", side_effect=NO_PROCESS),
              patch("subprocess.run", side_effect=NO_PROCESS), patch("os.system", side_effect=NO_PROCESS),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            step = views.following(flow, None)
        self.assertEqual(((flow.data, flow.cfg, flow.task, flow.pipeline), self.files()), before)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
        self.assertTrue(step["text"])
        self.assertTrue(step["commands"])
        return step

    def offered(self, flow, step):
        return [name for name in flow.cfg["providers"]
                if any(f"--provider {name}" in line for line in step["commands"])]

    def cases(self, *pipelines):
        for pipeline in pipelines:
            for stage in STAGES:
                with self.subTest(pipeline=pipeline, resume_stage=stage):
                    yield pipeline, stage

    def test_provider_independence_never_offers_another_provider(self):
        self.report("F001/red-2", "claude", NOW + 1800, STOPPED)
        self.report("F002/green-1", "codex", NOW + 60)
        for pipeline, stage in self.cases({"independence": "provider"}, {}):
            flow = self.flow(pipeline, stage, ("claude", "codex", "gemini"))  # gemini is free and still not offered
            step = self.step(flow)
            self.assertFalse([line for line in step["commands"] if "--provider" in line], step["commands"])
            self.assertNotIn("--provider", step["text"])
            self.assertIn("cross-provider review", step["text"].lower())
            self.assertTrue(any(" status F001" in line for line in step["commands"]), step["commands"])
            self.assertIn(views.epoch(NOW + 1800), step["text"])  # the reset of the provider that ran out

    def test_provider_independence_without_a_known_reset(self):
        for pipeline, stage in self.cases({"independence": "provider"}, {}):
            step = self.step(self.flow(pipeline, stage))
            self.assertFalse([line for line in step["commands"] if "--provider" in line], step["commands"])
            self.assertIn("cross-provider review", step["text"].lower())
            self.assertTrue(any(" status F001" in line for line in step["commands"]), step["commands"])

    def test_reopening_keeps_the_roles_and_checkpoint(self):
        flow = self.flow({}, "IMPLEMENTATION")
        self.report("F002/check", "claude", NOW, STOPPED)
        step = self.step(flow)
        self.assertEqual(step["commands"], [views.command(flow, "resume")])
        self.assertIn("cross-provider review", step["text"])

    def test_refusal_before_the_call_names_the_provider_even_after_a_different_failure(self):
        flow = self.flow({}, "REFINING")
        flow.data["events"][-1]["note"] = "codex: quota"
        self.report("F002/check", "codex", NOW + 200)
        self.report("F003/check", "claude", NOW + 900)
        step = self.step(flow)
        self.assertIn(views.epoch(NOW + 200), step["text"])
        self.assertNotIn(views.epoch(NOW + 900), step["text"])
        self.assertEqual(step["commands"], [views.command(flow, "status")])
        self.save("suggest/next", {"provider": "codex", "finished_at": "2027-01-15T08:00:00Z",
                                   "quota": {"status": "allowed"}})
        self.assertEqual(self.step(flow)["commands"], [views.command(flow, "resume")])

    def test_session_independence_offers_a_free_provider(self):
        for pipeline, stage in self.cases({"independence": "session"}):
            flow = self.flow(pipeline, stage)
            step = self.step(flow)
            self.assertEqual(self.offered(flow, step), ["codex"])
            self.assertTrue(any(" resume F001 --provider codex" in line for line in step["commands"]),
                            step["commands"])

    def test_session_independence_respects_real_refusals(self):
        self.report("F002/green-1", "codex", NOW + 3600)
        self.assertTrue(self.refused("codex"))
        for pipeline, stage in self.cases({"independence": "session"}):
            flow = self.flow(pipeline, stage, ("claude", "codex", "gemini"))
            step = self.step(flow)
            offered = self.offered(flow, step)
            self.assertEqual(offered, ["gemini"])
            for name in offered:  # the oracle: nothing is offered that the engine would stop before calling
                self.assertFalse(self.refused(name), name)
            flow = self.flow(pipeline, stage)  # without gemini nothing is left to offer
            step = self.step(flow)
            self.assertEqual(self.offered(flow, step), [])
            self.assertTrue(any(" status F001" in line for line in step["commands"]), step["commands"])


if __name__ == "__main__":
    unittest.main()
