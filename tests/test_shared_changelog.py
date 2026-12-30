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
RELEASED = "\n## Released\n\n- Historical note.\n"
LONG = "- New change, longer than any line that is taken out here, so that the length alone tells nothing.\n"
LAYERED = HEAD + """
- First change.

- Second change, which is
  long.
  - Its detail.

  Its second paragraph.
- Third change.
""" + RELEASED


def placements(log, notes):
    """Every log that holds these notes as well, each at any line under Unreleased and in any order."""
    if not notes:
        return [log]
    lines = log.splitlines(keepends=True)
    first = lines.index("## Unreleased\n") + 1
    last = next((at for at in range(first, len(lines)) if lines[at].startswith("## ")), len(lines))
    return [text for at in range(first, last + 1)
            for text in placements("".join([*lines[:at], notes[0], *lines[at:]]), notes[1:])]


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

    def approve(self, text):
        """The completed task was approved with this log."""
        self.expected[LOG] = {"kind": "F", "sha256": sha(text.encode())}
        self.archived.return_value = (self.expected, text)

    def joins(self, text, notes):
        """Whether a task can require every task that wrote one of these notes, each approved without the others."""
        for own in notes:
            approved = text
            for other in notes:
                approved = approved if other == own else approved.replace(other, "")
            self.approve(approved)
            try:
                self.check(text)
            except requirements.SourceRequired:
                return False
        return True

    def assert_blocks(self, text):
        with self.assertRaisesRegex(requirements.SourceRequired, f"missing or differs: {LOG}[.] "):
            self.check(text)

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

    def test_notes_of_two_parallel_tasks_fit_together_at_every_place_and_in_every_order(self):
        notes = ["- Matching.\n", "- Storage.\n"]
        for log, places in [(HEAD + "\n- Earlier.\n" + RELEASED, 20), (HEAD + RELEASED, 6),
                            (HEAD + "- Earlier.\n" + RELEASED, 12)]:
            with self.subTest(log=log):
                self.assertEqual(sum(self.joins(text, notes) for text in placements(log, notes)), places)

    def test_parallel_notes_under_a_linked_unreleased_heading_preserve_earlier_releases(self):
        heading = "# Changelog\n\n## [Unreleased]\n\n### Added\n\n"
        release = "\n## [1.0.0]\n\n- Historical.\n"
        notes = ["- Matching.\n", "- Storage.\n"]
        for first, second in (notes, notes[::-1]):
            self.assertTrue(self.joins(heading + first + second + release, notes))
        self.approve(heading + notes[0] + release)
        self.assert_blocks(heading + notes[0] + release.replace("- Historical", notes[1] + "- Historical"))
        self.assert_blocks(heading.replace("[Unreleased]", "Unreleased") + "".join(notes) + release)
        self.assert_blocks(heading + notes[1] + release)

    def test_more_tasks_and_groups_of_notes_fit_together_as_well(self):
        notes = ["- Matching.\n", "- Storage.\n", "- Receipts.\n"]
        for log, tasks, places in [(HEAD + "\n- Earlier.\n" + RELEASED, 3, 120), (HEAD + "\n- Earlier.\n", 3, 60),
                                   (HEAD + "\n### Added\n\n- Earlier.\n\n### Fixed\n" + RELEASED, 2, 72)]:
            with self.subTest(log=log):
                logs = placements(log, notes[:tasks])
                self.assertEqual(sum(self.joins(text, notes[:tasks]) for text in logs), places)

    def test_a_new_note_never_comes_between_an_approved_note_and_what_belongs_to_it(self):
        self.approve(LAYERED)
        for line in ("- First change.", "- Second change, which is", "- Third change.", "## Released"):
            with self.subTest(before=line):
                self.check(LAYERED.replace(line, "- New change.\n" + line))
        for line in ("  long.", "  - Its detail.", "\n  Its second paragraph.", "  Its second paragraph."):
            with self.subTest(before=line):
                self.assert_blocks(LAYERED.replace(line, "- New change.\n" + line))

    def test_only_whole_new_notes_can_stand_among_the_approved_ones(self):
        self.approve(LAYERED)
        for new in ("New change.\n", "  New change.\n", "  - New detail.\n", "* New change.\n", "- \n", "-New.\n",
                    "- x\x1b[31my\n", "- New change.\r\n", "- New\u2028change.\n", "\n", "### New\n",
                    "- New change.\n  It goes on.\n", "- New change. ",
                    "<<<<<<< HEAD\n- New change.\n=======\n", ">>>>>>> verrun/F002\n"):
            with self.subTest(new=new):
                self.assert_blocks(LAYERED.replace("- Third", new + "- Third"))
        for approved, new in [("- First change.\n", "- New change."), ("- First change.", "\n- New change.\n")]:
            self.approve(HEAD + "\n" + approved)
            with self.subTest(approved=approved, new=new):  # a line without its end is not whole
                self.assert_blocks(HEAD + "\n" + approved + new)

    def test_a_new_note_does_not_hide_a_lost_edited_or_moved_line(self):
        self.approve(LAYERED)
        added = LAYERED.replace("- Third", LONG + "- Third")
        for old, new in [("- First change.\n", ""), ("First change.", "First change, edited."), ("  long.\n", ""),
                         ("  long.", " long."), ("- First change.\n\n", "- First change.\n"),
                         ("- First change.\n", "- New first change.\n"),
                         ("# Changelog\n", "# Changelog\n\n- New change.\n"), ("# Changelog\n", "# Changes\n"),
                         ("## Unreleased\n", "")]:
            with self.subTest(old=old, new=new):
                self.assert_blocks(added.replace(old, new, 1))
        first, third = "- First change.\n", "- Third change.\n"
        self.assert_blocks(added.replace(first, "- X.\n").replace(third, first).replace("- X.\n", third))

    def test_older_releases_stay_as_they_were(self):
        self.approve(LAYERED)
        added = LAYERED.replace("- Third", LONG + "- Third")
        for text in (LAYERED, added):
            for old, new in [("- Historical", "- New change.\n- Historical"), ("Historical", "Edited"),
                             ("- Historical note.\n", ""), ("## Released", "## Released later"),
                             ("- First", "## New release\n\n- First"),
                             ("## Released", "## New release\n\n## Released")]:
                with self.subTest(text=text, old=old, new=new):
                    self.assert_blocks(text.replace(old, new))
        self.assert_blocks(added + "- Another new change.\n")
        for older in ("### 1.0.1\n", "# 1.0\n", "1.0\n---\n"):  # releases that do not start with ##
            self.approve(HEAD + "\n- First change.\n\n" + older + "\n- Old change.\n\n- Older change.\n")
            with self.subTest(older=older):
                self.assert_blocks(self.archived.return_value[1].replace("- Older", "- New change.\n- Older"))

    def test_a_list_inside_other_text_is_not_the_list_of_notes(self):
        for before, after in [("```\n", "```\n"), ("<!--\n", "-->\n"), ("Steps to upgrade:\n", "")]:
            self.approve(HEAD + "\n- First change.\n\n" + before + "- One.\n- Two.\n" + after + RELEASED)
            with self.subTest(before=before):
                self.assert_blocks(self.archived.return_value[1].replace("- Two", "- New change.\n- Two"))

    def test_a_note_among_the_others_needs_the_same_provenance_file_and_snapshot(self):
        added = APPROVED.replace("- Original change.\n", "- New change.\n- Original change.\n- Last change.\n")
        self.check(added)
        with self.assertRaises(requirements.SourceRequired):
            self.check(added, changed_after_snapshot=True)
        self.archived.return_value = (self.expected, None)  # named explicitly in the scope, or an older approval
        self.assert_blocks(added)
        self.archived.return_value = (self.expected, APPROVED)
        (self.root / LOG).chmod(0o755)
        self.assert_blocks(added)
