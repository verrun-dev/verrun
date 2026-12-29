"""Approved deletions are absence, including in Git, the editor and later source prerequisites."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import adoption, candidate_views, cli_worktree, commit, display, source_requirements, worktree
from verrun.core import Blocked, identity, sha
from verrun.policy.candidate import candidate_digest, deleted_files
from verrun.task_views import approvals
from verrun.workflow import Workflow

OLD = "legacy/src/main/java/Old.java"
NEW = "domain/src/main/java/Old.java"
EMPTY = "domain/src/main/java/Empty.java"
TEXT = "class Old {}\n"


class DeletionDeliveryTest(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary).resolve() / "project"
        self.root.mkdir()
        self.git("init", "-q")
        for key, value in (("user.name", "Owner"), ("user.email", "owner@example.invalid"),
                           ("commit.gpgsign", "false"), ("core.hooksPath", "/dev/null")):
            self.git("config", key, value)
        (self.root / OLD).parent.mkdir(parents=True)
        (self.root / OLD).write_text(TEXT)
        self.git("add", OLD)
        self.git("commit", "-qm", "base")
        cfg = {"workspace": {"files": [], "prefixes": ["legacy/", "domain/"]},
               "quality": {"build_directories": []}, "file_rules": None}
        base = identity(self.root, cfg)
        edits = {OLD: "", NEW: TEXT, EMPTY: ""}
        self.data = {"baseline": base, "refinement": {"title": "Move Old", "delete_files": [OLD]},
                     "edits": edits, "derived": {EMPTY: "generate"}, "stage": "COMPLETED"}
        self.digest = candidate_digest(self.data)
        binding = {"diff_hash": self.digest, "tested": self.digest, "exported_diff": "export",
                   "baseline_commit": base["commit"], "source_fingerprint": base["fingerprint"]}
        self.data.update(approvals={"final": {"binding": binding, "at": "now"}}, verified_candidate=self.digest,
                         exported_diff={"sha256": "export"})
        self.flow = SimpleNamespace(root=self.root, cfg=cfg, task={"id": "F001", "kind": "refactor"},
                                    data=self.data, state=SimpleNamespace(directory=self.root / ".verrun/local/F001"),
                                    prepare=lambda: None, candidate_hash=lambda: self.digest, pipeline="standard")

    def git(self, *args):
        return commit.text(self.root, *args)

    def test_commit_removes_only_the_named_file_and_preserves_unrelated_owner_state(self):
        (self.root / OLD).write_text("owner staged this\n")
        self.git("add", OLD)
        (self.root / OLD).write_text("owner then edited this\n")
        staged = self.git("ls-files", "--stage")
        planned = commit.plan(self.flow)
        self.assertEqual(planned["deleted"], {OLD})
        made = commit.create(self.root, planned)
        self.assertEqual(set(commit.tree(self.root, made)), {NEW, EMPTY})
        self.assertEqual(self.git("show", f"{made}:{EMPTY}"), "")
        self.assertEqual(self.git("show", f"{made}:{NEW}"), TEXT.strip())
        self.assertEqual(commit.available(self.flow), made)
        self.assertEqual(commit.compare(self.root, self.data, made)["content"], "match")
        self.assertEqual(self.git("ls-files", "--stage"), staged)
        self.assertEqual((self.root / OLD).read_text(), "owner then edited this\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), planned["base"])

    def test_branch_with_empty_placeholder_is_not_a_deletion(self):
        planned = commit.plan(self.flow)
        made = commit.create(self.root, {**planned, "deleted": ()})
        self.assertNotEqual(candidate_digest({**self.data, "refinement": {}}), self.digest)
        self.assertEqual(commit.compare(self.root, self.data, made)["differences"],
                         [{"path": OLD, "reason": "deleted candidate file is still present"}])
        with self.assertRaisesRegex(Blocked, "not exactly"):
            commit.available(self.flow)
        self.assertEqual(self.git("rev-parse", "verrun/F001"), made)

    def test_cannot_delete_missing_path_or_a_file_with_replacement_text(self):
        plan = commit.plan(self.flow)
        for path in (NEW, EMPTY):
            with self.subTest(path=path), self.assertRaises(Blocked):
                commit.create(self.root, {**plan, "deleted": {path}})
        self.assertFalse(self.git("branch", "--list", plan["branch"]))

    def test_patch_and_prerequisite_require_absence_even_if_manifest_omits_the_old_path(self):
        expected = source_requirements.expected_files(self.data)
        self.assertIsNone(expected[OLD])
        self.assertEqual(commit.patch_status(self.root, self.data), "unapplied")
        (self.root / NEW).parent.mkdir(parents=True)
        (self.root / NEW).write_text(TEXT)
        (self.root / EMPTY).touch()
        (self.root / OLD).write_bytes(b"")
        self.assertEqual(commit.patch_status(self.root, self.data), "partial")
        current = identity(self.root, self.flow.cfg)["manifest"]
        del current[OLD]
        self.assertEqual(source_requirements.missing_files(self.root, expected, None, current), [OLD])
        (self.root / OLD).unlink()
        self.assertEqual(commit.patch_status(self.root, self.data), "applied")
        self.assertFalse(source_requirements.missing_files(self.root, expected, None, current))
        self.git("add", "-A")
        self.assertEqual(commit.patch_status(self.root, self.data), "staged")
        (self.root / OLD).symlink_to("nowhere")
        self.assertEqual(commit.patch_status(self.root, self.data), "partial")
        self.assertEqual(source_requirements.missing_files(self.root, expected, None, current), [OLD])

    def test_git_apply_handles_crlf_missing_final_newline_and_empty_file_alongside_other_edits(self):
        stale = "domain/src/main/java/Before.java"
        final = "legacy/src/main/java/Order.java"
        (self.root / stale).parent.mkdir(parents=True)
        (self.root / stale).touch()
        (self.root / OLD).write_bytes(b"package demo;\r\nclass Old {}")
        (self.root / final).write_text("class Order {}\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "include a zero-byte file and a source without final newline")
        self.data["baseline"] = identity(self.root, self.flow.cfg)
        self.data["edits"].update({stale: "", final: "class Order extends Old {}\n"})
        self.data["refinement"]["delete_files"].append(stale)
        diff = Workflow.diff_text(self.flow)
        self.assertIn("+++ /dev/null", diff)
        commit.git(self.root, "apply", "--check", "-", data=diff.encode())
        commit.git(self.root, "apply", "-", data=diff.encode())
        self.assertFalse((self.root / stale).exists())
        self.assertFalse((self.root / OLD).exists())
        self.assertEqual((self.root / NEW).read_text(), TEXT)
        self.assertEqual((self.root / final).read_text(), self.data["edits"][final])
        self.assertEqual((self.root / EMPTY).read_bytes(), b"")
        self.assertEqual(commit.patch_status(self.root, self.data), "applied")

    def test_manual_proposals_do_not_gain_permission_to_delete_files(self):
        made = commit.create(self.root, commit.plan(self.flow))
        self.flow.task.update(implementation_files=[OLD, NEW, EMPTY], test_files=[])
        with self.assertRaisesRegex(Blocked, "no deletions"):
            adoption._candidate(self.flow, made)

    def test_final_approval_distinguishes_removal_from_a_new_empty_file(self):
        self.flow.planned = lambda: True
        self.data["exported_diff"]["path"] = "candidate.diff"
        self.data["final_review"] = {"verdict": "APPROVED"}
        _, rows = approvals.final(self.flow, {"diff_hash": self.digest}, Workflow.diff_text(self.flow), [],
                                  command=lambda *_: "diff", file_name=str, colour=False)
        lines = dict(rows)["You approve"]
        self.assertTrue(any(OLD in line and "(deleted)" in line for line in lines))
        self.assertTrue(any(EMPTY in line and "(new file)" in line for line in lines))

    def test_review_and_viewer_show_only_the_before_copy_of_a_deleted_file(self):
        before, after = cli_worktree.review_copies(self.flow)
        self.assertEqual((before / OLD).read_text(), TEXT)
        self.assertFalse((after / OLD).exists())
        self.assertEqual((after / EMPTY).read_bytes(), b"")
        self.assertEqual(display.viewer_commands("vscode", before, after, [OLD], which=lambda cmd: cmd),
                         [["code", str(before / OLD)]])

    def test_ide_refresh_restores_a_withdrawn_deletion_and_keeps_an_owner_recreation(self):
        def sync():
            return cli_worktree.sync(self.flow, None, always=True, announce=False)

        first = sync()
        tree = first["path"]
        self.assertFalse((tree / OLD).exists())
        self.assertTrue((tree / EMPTY).is_file())
        self.assertEqual(sync()["foreign"], [])
        del self.data["edits"][OLD]
        self.assertEqual(sync()["foreign"], [])
        self.assertEqual((tree / OLD).read_text(), TEXT)
        self.data["edits"][OLD] = ""
        sync()
        self.assertFalse((tree / OLD).exists())
        (tree / OLD).touch()
        self.assertEqual(sync()["foreign"], [OLD])
        self.assertEqual(worktree.remove(self.root, self.flow.state.directory, "F001"), [OLD])
        self.assertTrue((tree / OLD).exists())
        self.assertEqual((self.root / OLD).read_text(), TEXT)

    def test_empty_file_deletion_and_normal_deletion_are_each_counted_once(self):
        patch = (f"diff --git a/{OLD} b/{OLD}\ndeleted file mode 100644\n"
                 f"--- a/{OLD}\n+++ /dev/null\n@@ -1 +0,0 @@\n-{TEXT}"
                 f"diff --git a/{EMPTY} b/{EMPTY}\ndeleted file mode 100755\n")
        files = candidate_views.changes(patch)
        self.assertEqual([(f["path"], f["deleted"], f["removed"]) for f in files],
                         [(OLD, True, 1), (EMPTY, True, 0)])
        self.assertIn("(deleted)", candidate_views.changes_text(files)[1])
        manifest = {OLD: {"kind": "F", "sha256": sha(b"")}}
        self.assertEqual(commit.differing({OLD: ""}, manifest, deleted_files(self.data)), [OLD])
        self.assertEqual(commit.differing({OLD: ""}, manifest), [])
