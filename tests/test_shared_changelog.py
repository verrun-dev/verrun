"""A source dependency can tolerate new release notes only for a controller-added changelog."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import source_requirements as requirements
from verrun.core import read_manifest, sha
from verrun.rules import Rules
from verrun.workflow import refinement_checkpoint


LOG = "CHANGELOG.md"
HEAD = "# Changelog\n\n## Unreleased\n"
BODY = "\n- Original change.\n\n## Released\n\n- Historical note.\n"
NOTE = "\n- Independent change.\n"
APPROVED = HEAD + BODY


class SharedChangelog(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.flow = SimpleNamespace(root=self.root, task={"requires_source": ["F001"]})
        self.expected = {name: {"kind": "F", "sha256": sha(text.encode())}
                         for name, text in [(LOG, APPROVED), ("src.py", "first\n")]}
        (self.root / "src.py").write_text("first\n")
        self.archived = self.enterContext(patch.object(requirements, "required_files",
                                                     return_value=(self.expected, APPROVED)))

    def check(self, text, *, changed_after_snapshot=False):
        file = self.root / LOG
        if text is not None:
            file.write_bytes(text.encode())
        manifest = read_manifest(self.root, self.expected)[1]
        if changed_after_snapshot:
            file.write_text(APPROVED + NOTE + NOTE)
        requirements.check(self.flow, manifest)

    def test_new_notes_at_top_and_end_preserve_every_approved_byte(self):
        for text in [APPROVED, HEAD + NOTE + BODY, APPROVED + NOTE, HEAD + NOTE + NOTE + BODY]:
            with self.subTest(text=text):
                self.check(text)

    def test_edited_reordered_or_missing_note_still_blocks(self):
        for text in [None, HEAD + NOTE, APPROVED.replace("Original", "Edited"), APPROVED[:-1] + NOTE.lstrip(),
                     APPROVED.replace("Original change.", "Historical note."), NOTE + APPROVED,
                     APPROVED + "unrelated prose\n", APPROVED + "\n", APPROVED + "- x\x00y\n"]:
            with self.subTest(text=text), self.assertRaisesRegex(requirements.SourceRequired, LOG):
                self.check(text)

    def test_explicit_and_legacy_logs_still_need_exact_bytes(self):
        self.archived.return_value = (self.expected, None)
        self.check(APPROVED)
        with self.assertRaisesRegex(requirements.SourceRequired, LOG):
            self.check(APPROVED + NOTE)

    def test_mode_change_and_read_race_are_rejected(self):
        with self.assertRaises(requirements.SourceRequired):
            self.check(APPROVED + NOTE, changed_after_snapshot=True)
        (self.root / LOG).chmod(0o755)
        with self.assertRaises(requirements.SourceRequired):
            self.check(APPROVED + NOTE)

    def test_other_source_stays_exact(self):
        (self.root / "src.py").write_text("first\nsecond\n")
        with self.assertRaisesRegex(requirements.SourceRequired, "src.py"):
            self.check(APPROVED + NOTE)

    def test_only_the_added_path_sets_provenance(self):
        detail = dict(implementation_files=["src.py", LOG])
        self.assertTrue(refinement_checkpoint({}, detail, ["src.py"])["automatic_changelog"])
        self.assertNotIn("automatic_changelog", refinement_checkpoint({}, detail, ["src.py", LOG]))
        self.assertNotIn("automatic_changelog", refinement_checkpoint({}, dict(implementation_files=[]), []))

    def test_link_to_an_extended_log_is_not_the_approved_regular_file(self):
        target = self.root / "other.md"
        target.write_text(APPROVED + NOTE)
        (self.root / LOG).symlink_to(target)
        with self.assertRaisesRegex(requirements.SourceRequired, LOG):
            self.check(None)

    def test_provenance_is_part_of_approval_and_cannot_be_added_afterwards(self):
        rules = Rules()
        rules.cfg = {"quality": {}}
        rules.data = {"refinement": dict(test_files=[], implementation_files=["src.py", LOG], verification="green")}
        explicit = rules.approved_scope()
        self.assertNotIn("automatic_changelog", explicit)
        rules.data["automatic_changelog"] = True
        self.assertTrue(rules.approved_scope()["automatic_changelog"])
        self.assertNotEqual(rules.approved_scope(), explicit)
