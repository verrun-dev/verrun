"""Upgrade exercises at the owner and private queue boundaries, with real local Git only."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(1, str(Path(__file__).resolve().parent))

import test_managed_feature as managed
from verrun import readiness
from verrun.cli_commands import batch_order
from verrun.core import Blocked, load_config
from verrun.features import private
from verrun.kernel import json_sha
from verrun.policy import approval_points


def legacy_keys(cfg, release):
    """Reproduce the b4 disk format without using either new settings function."""
    with patch.object(readiness, "__version__", release):
        fields = [readiness.setup_digest(cfg), cfg["budget"], cfg["pipelines"],
                  cfg["verrun"]["max_correction_iterations"], cfg["classification"]]
    if preferred := cfg["verrun"].get("preferred_pipeline"):
        fields.append({"preferred_pipeline": preferred})
    if policy := approval_points.identity(cfg):
        fields.append(policy)
    setup = json_sha(fields)
    choices = {k: cfg["verrun"].get(k) for k in ("lessons", "context_budget_bytes", "context_budgets")}
    return setup, json_sha([setup, cfg["providers"], cfg["roles"], choices])


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        job = self.job = managed.RunnerTest()
        self.addCleanup(job.doCleanups)
        job.setUp()
        self.assertEqual(job.launch(), 2)
        argv, self.target, _ = job.commands[0]
        self.pin = argv[3]
        self.owner = self.target.with_suffix(".json")
        self.progress = self.target / ".verrun/local/batch/progress.json"
        self.cfg = load_config(self.target / ".verrun/verrun.toml")
        job.args.resume, job.doc = True, None

    def legacy(self, release):
        record = json.loads(self.owner.read_text())
        record.pop("engine", None)
        _, record["settings"] = legacy_keys(self.job.cfg, release)
        self.owner.write_text(json.dumps(record))
        setup, _ = legacy_keys(self.cfg, release)
        self.progress.write_text(json.dumps(dict(pin=self.pin, setup=setup, applied=[], pending=None)))

    def test_old_records_resume_in_place_and_keep_the_pinned_order(self):
        for version in ("0.8.0b1", "0.8.0b2", "0.8.0b3", "0.8.0b4"):
            with self.subTest(version=version):
                self.legacy(version)
                before = self.owner.read_bytes(), self.progress.read_bytes()
                self.assertEqual(self.job.launch(), 2)
                self.assertEqual(self.job.commands[-1][:2], self.job.commands[0][:2])
                self.assertEqual((self.owner.read_bytes(), self.progress.read_bytes()), before)

    def test_new_record_keeps_starting_release_and_cache_still_tracks_exact_version(self):
        record = json.loads(self.owner.read_text())
        self.assertEqual(record["engine"], private.__version__)
        cache = readiness.setup_digest(self.cfg)
        with patch.object(readiness, "__version__", "99.1.0b2"), patch.object(private, "__version__", "99.1.0b2"):
            self.assertNotEqual(readiness.setup_digest(self.cfg), cache)
            self.assertEqual(self.job.launch(), 2)
            self.assertEqual(json.loads(self.owner.read_text()), record)
        self.owner.write_text(json.dumps(dict(record, engine="99.1.0b2")))
        with self.assertRaises(Blocked):
            self.job.launch()

    def test_only_a_known_legacy_encoding_and_complete_settings_match_can_continue(self):
        self.legacy("0.8.0b4")
        for key in ("preferred_pipeline", "lessons", "max_correction_iterations"):
            cfg = deepcopy(self.job.cfg)
            cfg["verrun"][key] = {"preferred_pipeline": "standard", "lessons": True,
                                  "max_correction_iterations": 123}[key]
            with self.subTest(key=key), self.assertRaises(Blocked):
                private.restore(self.job.root, self.target, cfg)
        with patch.dict("os.environ", JAVA_HOME=str(self.job.home / "different-jdk")), self.assertRaises(Blocked):
            self.job.launch()
        self.legacy("99.1.0b1")
        with self.assertRaises(Blocked):
            self.job.launch()
        self.assertEqual(len(self.job.commands), 1)

    def test_approval_does_not_reuse_subscription_consent_revoked_at_the_prompt(self):
        job = self.job
        ask = job.answer

        def revoke(prompt):
            personal = job.root / job.local
            personal.write_text(personal.read_text().replace(" = true", " = false"))
            return ask(prompt)

        job.answer = revoke
        self.assertEqual(job.launch(), 2)
        self.assertEqual(job.commands[-1][0], job.commands[0][0][:4])

    def test_a_different_owner_pin_during_confirmation_stops_before_dispatch(self):
        def replace(prompt):
            self.owner.write_text(json.dumps(dict(json.loads(self.owner.read_text()), pin="3" * 64)))
            return "yes"

        self.job.answer = replace
        with self.assertRaisesRegex(Blocked, "changed during confirmation"):
            self.job.launch()
        self.assertEqual(len(self.job.commands), 1)

    def test_missing_task_stops_before_consent(self):
        intake = self.target / ".verrun/local/tasks/F001/intake.json"
        intake.unlink()
        with self.assertRaises(Blocked):
            self.job.launch()
        self.assertEqual(len(self.job.commands), 1)
        self.assertEqual(len(self.job.prompts), 1)

    def test_bad_progress_does_not_get_rewritten_or_dispatched(self):
        for key in ("pin", "setup"):
            self.legacy("0.8.0b4")
            state = json.loads(self.progress.read_text())
            state[key] = "c" * 64
            self.progress.write_text(json.dumps(state))
            with self.assertRaises(Blocked):
                self.job.launch()
            self.assertEqual(json.loads(self.progress.read_text()), state)
        self.assertEqual(len(self.job.commands), 1)
        self.assertEqual(len(self.job.prompts), 1)


if __name__ == "__main__":
    unittest.main()
