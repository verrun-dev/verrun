"""Tests for the tracked review finding registry (CR-001...) and structured SCOPE_REQUIRED contract."""
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, load_config
from verrun.rules import (finding_prefix, finding_registry_digest, open_findings, stage_verdicts_with_scope,
                          tracked_review_properties, update_finding_registry, validate_previous_findings,
                          validate_round_findings, validate_scope_request)

MARK = "[review registry]"
SETTINGS = textwrap.dedent('''\
    schema_version = 2
    project = "demo"

    [quality]
    diff = ["git", "diff", "--check"]
    build_directories = ["build"]
    build_paths = ["reports/"]

    [quality.red]
    argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/red.xml", "{test_file}"]
    reports = "build/red.xml"

    [[quality.checks]]
    name = "UNITTEST"
    argv = ["python3", "-B", "{engine_unittest_junit}", "--path", "src", "--output", "build/tests.xml", "--discover", "tests"]
    reports = { tests = "build/tests.xml" }

    [[quality.derived]]
    name = "GEN"
    argv = ["python3", "-B", "scripts/gen.py"]
    paths = ["src/generated/"]

    [workspace]
    files = ["README.md"]
    prefixes = ["src/", "tests/"]

    [classification]
    source_extensions = [".py"]
    production_directories = ["src"]
    test_directories = ["tests"]
    documentation_extensions = [".md"]
    documentation_files = ["README.md"]
    documentation_directories = []
    ''')


def make_repo(root):
    (root / "src").mkdir()
    (root / "tests").mkdir()
    (root / "src/a.py").write_text("VALUE = 1\n")
    (root / "tests/test_a.py").write_text("def test_ok(): assert True\n")
    (root / "README.md").write_text("# demo\n")
    cfg_path = root / "verrun.toml"
    cfg_path.write_text(SETTINGS)
    return load_config(cfg_path, include_local=False)


class FindingRegistryTest(unittest.TestCase):
    def test_assigns_role_prefixes_and_tracks_round_two_closures(self):
        self.assertEqual([finding_prefix(r) for r in ("code_reviewer", "security_reviewer", "architect", "tester")],
                         ["CR", "SR", "AR", "TR"], MARK)
        self.assertNotIn("previous_findings", tracked_review_properties(False, round_number=1), MARK)
        self.assertIn("previous_findings", tracked_review_properties(True, round_number=2), MARK)

        registry, _ = update_finding_registry(
            [], role="code_reviewer", round_number=1, candidate="cand-1",
            findings=[
                {"text": "Missing commit check", "severity": "blocking", "edits": ["src/a.py"]},
                {"text": "Consider renaming local", "severity": "note"},
            ],
        )
        self.assertEqual([item["id"] for item in registry], ["CR-001"], MARK)
        registry, _ = update_finding_registry(
            registry, role="security_reviewer", round_number=1, candidate="cand-1",
            findings=[{"text": "Check symlink handling", "severity": "note", "security": True}],
            security=True,
        )
        self.assertEqual([item["id"] for item in registry], ["CR-001", "SR-001"], MARK)
        self.assertEqual(len(open_findings(registry)), 2, MARK)
        self.assertEqual(len(open_findings(registry, role="code_reviewer")), 1, MARK)

        digest_before = finding_registry_digest(registry)
        updated, _ = update_finding_registry(
            registry, role="code_reviewer", round_number=2, candidate="cand-2",
            findings=[{"text": "Regression in helper", "severity": "blocking", "origin": "introduced"}],
            previous_findings=[{"id": "CR-001", "status": "resolved", "evidence": "Added commit verification test"}],
        )
        self.assertEqual([item["id"] for item in updated], ["CR-001", "SR-001", "CR-002"], MARK)
        self.assertEqual([item["id"] for item in open_findings(updated)], ["SR-001", "CR-002"], MARK)
        self.assertNotEqual(finding_registry_digest(updated), digest_before, MARK)

    def test_enforces_complete_disposition_and_late_blocking_origin(self):
        with self.assertRaisesRegex(Blocked, "Open findings must be addressed: CR-001"):
            validate_previous_findings([], ["CR-001"])
        with self.assertRaisesRegex(Blocked, "Unexpected or duplicate"):
            validate_previous_findings(
                [{"id": "CR-999", "status": "resolved", "evidence": "Invented ID"}], ["CR-001"])
        with self.assertRaisesRegex(Blocked, "Unexpected or duplicate"):
            validate_previous_findings(
                [
                    {"id": "CR-001", "status": "resolved", "evidence": "First"},
                    {"id": "CR-001", "status": "resolved", "evidence": "Second"},
                ], ["CR-001"])
        with self.assertRaisesRegex(Blocked, "Round 1 reviews cannot contain previous_findings"):
            validate_round_findings([], round_number=1, previous_findings=[{"id": "CR-001", "status": "resolved", "evidence": "x"}])
        for bad_origin in (None, "unresolved", "decision"):
            with self.subTest(origin=bad_origin), self.assertRaisesRegex(Blocked, "origin 'introduced' or 'missed'"):
                validate_round_findings(
                    [{"text": "New late blocker", "severity": "blocking", "origin": bad_origin}],
                    round_number=2, previous_findings=[], open_ids=(),
                )
        kept, prev = validate_round_findings(
            [{"text": "Harmless note", "severity": "note", "origin": None}],
            round_number=2, previous_findings=[], open_ids=(),
        )
        self.assertEqual((len(kept), len(prev)), (1, 0), MARK)


class ScopeRequestTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.cfg = make_repo(self.root)

    def test_valid_scope_request_and_mutual_exclusion_with_changes(self):
        self.assertIn("SCOPE_REQUIRED", stage_verdicts_with_scope("implement"), MARK)
        self.assertNotIn("SCOPE_REQUIRED", stage_verdicts_with_scope("refine"), MARK)
        req = [{"path": "tests/test_a.py", "operation": "update_existing_test",
                "reason": "Existing assertion checks the old exit code"}]
        kept = validate_scope_request(self.cfg, req, verdict="SCOPE_REQUIRED", changes=[], root=self.root)
        self.assertEqual(kept, req, MARK)
        with self.assertRaisesRegex(Blocked, "cannot be combined with file changes"):
            validate_scope_request(self.cfg, req, verdict="SCOPE_REQUIRED",
                                   changes=[{"path": "src/a.py", "before": "1", "after": "2"}], root=self.root)
        with self.assertRaisesRegex(Blocked, "only allowed with verdict SCOPE_REQUIRED"):
            validate_scope_request(self.cfg, req, verdict="DELIVERED", changes=[], root=self.root)
        self.assertEqual(validate_scope_request(self.cfg, [], verdict="DELIVERED", changes=[], root=self.root), [])

    def test_rejects_unsafe_or_mismatched_scope_requests(self):
        link = self.root / "src/link.py"
        link.symlink_to(self.root / "src/a.py")
        cases = [
            ("escape", "../secret.py", "read_context", "Need file", Blocked),
            ("symlink", "src/link.py", "modify_file", "Need file", Blocked),
            ("build output", "build/out.py", "create_file", "Need file", Blocked),
            ("build path", "reports/r.py", "create_file", "Need file", Blocked),
            ("derived", "src/generated/x.py", "create_file", "Need file", Blocked),
            ("outside workspace", "docs/x.md", "modify_file", "Need file", Blocked),
            ("modify test via modify_file", "tests/test_a.py", "modify_file", "Sneak edit", Blocked),
            ("create existing", "src/a.py", "create_file", "Already exists", Blocked),
            ("secret reason", "src/a.py", "read_context", "Use sk-" + "Q" * 16, Blocked),
            ("multiline reason", "src/a.py", "read_context", "line1\nline2", Blocked),
            ("bad operation", "src/a.py", "delete_file", "Remove file", Blocked),
        ]
        for label, path, op, reason, exc in cases:
            with self.subTest(case=label), self.assertRaises(exc, msg=f"{MARK} {label}"):
                validate_scope_request(
                    self.cfg, [{"path": path, "operation": op, "reason": reason}],
                    verdict="SCOPE_REQUIRED", changes=[], root=self.root,
                )


if __name__ == "__main__":
    unittest.main()
