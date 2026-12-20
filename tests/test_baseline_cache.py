"""Baseline inventory reuse with local synthetic JUnit reports and no build commands."""
from collections import Counter
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import baseline_cache, checkpoints
from verrun.core import Blocked
from verrun.evidence.inventory import MethodId
from verrun.quality import Quality


class BaselineCacheTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cache = self.root / "cache"
        self.source = self.root / "green-evidence-cold/baseline-inventory"
        self.destination = self.root / "green-evidence-warm/baseline-inventory"
        self.source.mkdir(parents=True)
        self.destination.parent.mkdir()
        self.baseline = {"commit": "1" * 40, "fingerprint": "2" * 64}
        self.checks = [{"name": "UNIT", "argv": ["runner", "all"],
                        "reports": {"a": "cart/build/a.xml", "b": "build/b.xml"}},
                       {"name": "LINT", "argv": ["runner", "lint"], "when": "production"}]
        self.options = {"checks": self.checks, "build_directories": ["build"],
                        "red": {"argv": ["runner", "one", "{test_file}"], "reports": "build/red.xml"}}
        self.runtime = [{"runner": ["/tools/runner", 100]}, {}]
        self.policy = "3" * 64
        self.key = baseline_cache.key(self.baseline, self.options, self.runtime, self.policy, self.checks)
        self.assertIsNotNone(self.key)

        # Let the real collector normalize parameterized cases and capture report digests.
        quality = Quality({"quality": self.options})
        for group, path in self.checks[0]["reports"].items():
            file = self.root / path
            file.parent.mkdir(parents=True)
            file.write_text('<testsuite name="suite" tests="2" failures="0" errors="0">'
                            '<testcase classname="Cart" name="total[1]"/>'
                            '<testcase classname="Cart" name="total[2]"/></testsuite>')
            quality.collect(self.root, path, self.source, "UNIT-" + group)
        self.inventories = quality.inventories
        (self.source / "UNIT.stdout.log").write_bytes(b"two groups\n")
        (self.source / "LINT.stderr.log").write_bytes(b"")

    def save(self):
        baseline_cache.store(self.cache, self.key, self.source, self.inventories)

    def assert_miss(self, key):
        self.assertIsNone(baseline_cache.restore(self.cache, key, self.destination))
        self.assertFalse(self.destination.exists(), "a fresh run needs a clean evidence location")

    def test_hit_preserves_all_groups_multiplicities_and_standalone_green_evidence(self):
        self.assert_miss(self.key)
        self.save()
        expected = checkpoints.evidence_manifest(self.source, self.source)
        shutil.rmtree(self.source)
        found = baseline_cache.restore(self.cache, self.key, self.destination)
        self.assertEqual(found, {"UNIT-a": Counter({MethodId("cart", "Cart", "total"): 2}),
                                 "UNIT-b": Counter({MethodId("", "Cart", "total"): 2})})
        for name in expected:
            self.assertEqual((self.destination / name).stat().st_nlink, 1)
        green = self.destination.parent
        record = {"candidate": "changed", "evidence": green.name, "passed": True, "tests": 4,
                  "baseline_inventory": {"evidence": self.destination.name, "reduced": []}}
        checkpoint = {"baseline_commit": self.baseline["commit"], "policy_hash": self.policy, "records": [record],
                      "evidence": checkpoints.evidence_manifest(self.root, green)}
        shutil.rmtree(self.cache)
        self.assertEqual(checkpoints.evidence_manifest(self.destination, self.destination), expected)
        self.assertEqual(checkpoints.checked_records(self.root, checkpoint, self.baseline["commit"], self.policy,
                                                     stage="green", candidate="changed", complete=True, passing=True),
                         [record])
        candidate = Quality({"quality": self.options})
        candidate.inventories = self.inventories
        candidate.inventories["UNIT-a"][MethodId("cart", "Cart", "total")] -= 1
        reduced, = candidate.compare_baseline_inventory(found)
        self.assertEqual((reduced["group"], reduced["baseline"], reduced["candidate"]), ("UNIT-a", 2, 1))
        del candidate.inventories["UNIT-b"]
        with self.assertRaisesRegex(Blocked, "lost methods"):
            candidate.compare_baseline_inventory(found)

    def test_each_execution_input_invalidates_the_cached_run(self):
        self.save()
        inputs = [self.baseline, self.options, self.runtime, self.policy, self.checks]
        for index, change in (
                (0, {**self.baseline, "commit": "4" * 40}),
                (0, {**self.baseline, "fingerprint": "5" * 64}),
                (1, {**self.options, "build_directories": ["build", "out"]}),
                (2, [{"runner": ["/tools/runner", 101]}, {}]),
                (3, "6" * 64),
                (4, self.checks[:1])):
            with self.subTest(index=index, change=change):
                changed = inputs.copy()
                changed[index] = change
                key = baseline_cache.key(*changed)
                self.assertIsNotNone(key)
                self.assertNotEqual(key, self.key)
                self.assert_miss(key)
        with patch.object(baseline_cache, "EVIDENCE_VERSION", baseline_cache.EVIDENCE_VERSION + 1):
            self.assertNotEqual(baseline_cache.key(*inputs), self.key)
            self.assert_miss(self.key)

    def test_missing_runtime_never_forms_a_cache_key(self):
        for runtime in (None, [], [{}, {}], [{"runner": [None, None]}, {}]):
            with self.subTest(runtime=runtime):
                key = baseline_cache.key(self.baseline, self.options, runtime, self.policy, self.checks)
                self.assertIsNone(key)
                baseline_cache.store(self.cache, key, self.source, self.inventories)
                self.assert_miss(key)

    def test_changed_missing_extra_or_linked_cached_evidence_is_a_clean_miss(self):
        for kind in ("changed", "missing", "extra", "symlink", "directory-link", "hardlink"):
            with self.subTest(kind=kind):
                self.save()
                report, = self.cache.rglob("a.xml")
                original = self.source / "UNIT-a/a.xml"
                if kind == "changed":
                    report.write_bytes(report.read_bytes().replace(b"Cart", b"Part"))
                elif kind == "missing":
                    report.unlink()
                elif kind == "extra":
                    (report.parent / "extra.xml").write_bytes(b"")
                elif kind == "directory-link":
                    shutil.rmtree(report.parent)
                    report.parent.symlink_to(original.parent, target_is_directory=True)
                else:
                    report.unlink()
                    if kind == "symlink":
                        report.symlink_to(original)
                    else:
                        report.hardlink_to(original)
                self.assert_miss(self.key)
                shutil.rmtree(self.cache)

    def test_cache_cannot_follow_a_link_to_a_different_evidence_store(self):
        self.save()
        original = self.root / "other"
        self.cache.rename(original)
        self.cache.symlink_to(original, target_is_directory=True)
        self.assert_miss(self.key)

    def test_inventory_tampering_and_unreadable_metadata_are_misses(self):
        for damage in ("truncated", "changed"):
            with self.subTest(damage=damage):
                self.save()
                metadata = self.cache / self.key / "metadata.json"
                raw = metadata.read_bytes()
                self.assertIn(b"total", raw)
                metadata.write_bytes(b"{" if damage == "truncated" else raw.replace(b"total", b"other"))
                self.assert_miss(self.key)
                shutil.rmtree(self.cache)

    def test_empty_or_invalid_inventories_cannot_be_reused(self):
        method = MethodId("cart", "Cart", "total")
        for invalid in ({}, {"UNIT-a": Counter()}, {"UNIT-a": Counter({method: 0})},
                        {"UNIT-a": Counter({method: True})}):
            with self.subTest(inventory=invalid):
                baseline_cache.store(self.cache, self.key, self.source, invalid)
                self.assert_miss(self.key)


if __name__ == "__main__":
    unittest.main()
