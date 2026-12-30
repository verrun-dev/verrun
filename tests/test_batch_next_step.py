"""A preview of a large feature: which part to bring in, which work can go on, and why the rest waits.

Real Git and the real CLI on synthetic tasks. Each finished part is saved with the engine's own artifact, approval
and commit functions, and the engine's own source check is the answer the preview is held to. Every step a note ends
with is run as it is written. No model, build or sandbox starts.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from isolated_git import isolated_git
from verrun import commit, main as app
from verrun.cli_commands import batch_queue
from verrun.core import State, VerrunError, load_config
from verrun.intake import load_tasks, register
from verrun.workflow import Workflow

FIXTURE = Path(__file__).resolve().parent / "fixtures/python-project"
LOG = "# Changelog\n\n## Unreleased\n\n{}- Earlier change\n\n## 1.0.0\n\n- First release\n"


class NoModels:
    """Provider clients can be described, but no test here may call one."""
    subscription = claude = True
    retry_agent = False

    def __init__(self, *args, **kw):
        pass

    def ready(self, *args):
        return None

    def invoke(self, *args):
        raise AssertionError("A preview or a refused start called a model")


class BatchNextStepTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = isolated_git(Path(folder.name) / "home")
        home.start()
        self.addCleanup(home.stop)
        self.root = (Path(folder.name) / "swaps").resolve()
        shutil.copytree(FIXTURE, self.root)
        setup = self.root / ".verrun/verrun.toml"
        setup.write_text(setup.read_text().replace('[".gitignore"', '["CHANGELOG.md", ".gitignore"')
                         .replace('["README.md"', '["CHANGELOG.md", "README.md"'))
        (self.root / ".gitignore").write_text("build/\n.verrun/local/\n.verrun/verrun.local.toml\n__pycache__/\n")
        (self.root / "CHANGELOG.md").write_text(LOG.format(""))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.commit("baseline")
        (self.root / ".verrun/verrun.local.toml").write_text(
            "[verrun]\nsubscription_confirmed = true\nclaude_authorized = true\n")
        for name, value in (("unattended_execution_available", lambda isolated: True), ("Providers", NoModels)):
            patcher = patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def cli(self, *argv):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = app.main(list(argv), self.root)
        return code, out.getvalue(), err.getvalue()

    def config(self):
        cfg = load_config(self.root / ".verrun/verrun.toml")
        load_tasks(self.root, cfg)
        return cfg

    def register(self, title, *, needs=(), after=(), priority="P1"):
        return register(self.root, self.config(), title, "feature", priority, list(after), requires_source=needs)[0]

    def flow(self, key):
        cfg = self.config()
        task = cfg["tasks"][key]
        return Workflow(self.root, cfg, task, State(self.root / ".verrun/local" / key, task), None, None)

    def approve_scope(self, key, files):
        """Save a task as a run leaves it once its scope is approved on the current source."""
        flow = self.flow(key)
        flow.prepare()
        flow.data["pipeline"] = flow.pipeline = "fast"
        flow.data["refinement"] = {
            "outcome": "ready", "risk": "low", "pipeline": "fast", "verification": "green", "title": f"Part {key}",
            "paths": [], "test_files": [], "implementation_files": sorted(files), "red_suite": None}
        flow.configure_scope(flow.data["refinement"])
        if "CHANGELOG.md" in files:
            flow.data["automatic_changelog"] = True
        flow.data["policy_hash"] = flow.policy_hash()  # the approved scope is part of it
        flow.data["approvals"] = {"baseline": {"binding": flow.approval_value("baseline"), "at": "t"}}
        flow.data["stage"] = "REFINED"
        flow.state.save()
        return flow

    def finish(self, key, files):
        """Complete a part: saved diff, review, GREEN record and final approval, and its commit on verrun/ID."""
        flow = self.approve_scope(key, files)
        data = flow.data
        data["edits"] = files
        candidate = flow.candidate_hash()
        data.update(stage="COMPLETED", verified_candidate=candidate,
                    exported_diff=flow.artifact("candidate.diff", flow.diff_text()),
                    gates=[{"gate": "UNITTEST", "passed": True, "candidate": candidate, "tests": 2, "failures": 0,
                            "errors": 0, "skipped": 0, "evidence": "green-evidence-1"}],
                    final_review={"verdict": "APPROVED", "findings": [], "binding": flow.binding(diff=True),
                                  "artifact": flow.artifact("final-review.json", "{}")})
        data["approvals"]["final"] = {"binding": flow.approval_value("final"), "at": "t"}
        flow.state.save()
        commit.create(self.root, commit.plan(flow))

    def preview(self, *flags):
        code, out, err = self.cli("run-all", "--dry-run", "--json", "--isolated", *flags)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def text(self, *flags):
        code, out, err = self.cli("run-all", "--dry-run", *flags)
        self.assertEqual((code, err), (0, ""))
        return out.splitlines()

    def refusal(self, key):
        """The engine's own answer when this task starts, read without saving anything."""
        try:
            self.flow(key).prepare(write=False)
        except VerrunError as error:
            return str(error)
        return None

    def merge(self, note):
        """Run the merge a note ends with, exactly as it is written."""
        self.git(*shlex.split(note[note.rindex("git merge ") + 4:]))

    def everything(self):
        """Every file, what the index holds, every branch and what is checked out."""
        index = self.root / ".git/index"  # any git status may refresh the times it caches
        return ({path.relative_to(self.root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
                 for path in self.root.rglob("*") if path.is_file() and path != index},
                self.git("ls-files", "--stage"), self.git("for-each-ref"), self.git("rev-parse", "HEAD"))

    def inspect(self, note):
        """Run the step a note ends with, exactly as it is written, and hold it to only reading."""
        step = note.rpartition("Next: ")[2]
        tool, *words = shlex.split(step[re.search(r"git |\./verrun ", step).start():])
        before = self.everything()
        if tool == "git":
            done = subprocess.run(["git", *words], cwd=self.root, capture_output=True, text=True)
            shown = done.stdout + done.stderr
        else:
            shown = "".join(self.cli(*words)[1:])
        self.assertEqual(self.everything(), before, note)
        return shown

    def stop(self, key, files):
        """Stop a task after its scope was approved, as a failed build does."""
        flow = self.approve_scope(key, files)
        with redirect_stdout(StringIO()):
            flow.state.move("BLOCKED", "The build failed")

    def edit(self, key, **changes):
        path = self.root / f".verrun/local/tasks/{key}/intake.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def saved(self, key):
        return json.loads((self.root / f".verrun/local/{key}/state.json").read_text())

    # Which part to bring in

    def test_a_finished_part_on_its_branch_is_named_with_its_merge_and_the_work_it_does_not_hold_back(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.register("Matching", needs=["F002"])
        self.register("Receipts")
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})

        doc = self.preview()
        self.assertEqual((doc["first_eligible_id"], doc["execution_ready"]), ("F002", False))
        self.assertEqual(doc["ordering_note"],
                         "Batch stops at F002: verrun/F001 is not merged into this checkout, and F002 requires its "
                         "approved source. F004 does not wait for this. Next: review the branch and run "
                         "git merge verrun/F001")
        with patch.object(app, "IsolatedExecution"):
            code, out, err = self.cli("run-all", "--isolated")
        self.assertEqual(code, 2)
        self.assertIn("Batch stopped at F002", out)
        self.assertIn("Required source from F001 is missing or differs: src/contract.py", err)

        self.merge(doc["ordering_note"])
        merged = self.preview()
        self.assertEqual((merged["first_eligible_id"], merged["execution_ready"]), ("F002", True))
        self.assertNotIn("F001", merged["ordering_note"])
        self.assertIsNone(self.refusal("F002"))

    def test_a_join_names_one_missing_part_at_a_time_until_both_are_here(self):
        for title in ("Matching", "Storage"):
            self.register(title)
        self.register("Service", needs=["F002", "F001"])
        self.finish("F001", {"src/matching.py": "ONE = 1\n"})
        self.finish("F002", {"src/storage.py": "TWO = 2\n"})
        for part in ("F002", "F001"):
            doc = self.preview()
            self.assertFalse(doc["execution_ready"])
            self.assertTrue(doc["ordering_note"].endswith(f"git merge verrun/{part}"), doc["ordering_note"])
            self.assertIn(f"Required source from {part} is missing", self.refusal("F003"))
            self.merge(doc["ordering_note"])
        self.assertTrue(self.preview()["execution_ready"])
        self.assertIsNone(self.refusal("F003"))

    def test_a_file_taken_out_after_the_merge_is_shown_because_a_new_merge_does_nothing(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n", "src/names of days.py": "DAYS = 7\n"})
        self.git("merge", "-q", "verrun/F001")
        self.git("rm", "-q", "src/names of days.py")
        self.commit("Take one file out")
        self.assertIn("src/names of days.py", self.refusal("F002"))

        note = self.preview()["ordering_note"]
        self.assertEqual(note, "Batch stops at F002: src/names of days.py is not as approved in F001, although "
                               "verrun/F001 is merged. Next: see what differs with "
                               "git diff verrun/F001 -- 'src/names of days.py'")
        self.assertIn("-DAYS = 7", self.inspect(note))
        self.git("revert", "--no-edit", "HEAD")
        self.assertTrue(self.preview()["execution_ready"])
        self.assertIsNone(self.refusal("F002"))

    def test_a_file_that_lost_its_executable_bit_is_not_as_approved_either(self):
        tool = self.root / "src/tool.py"
        tool.write_text("VERSION = 0\n")
        tool.chmod(0o755)
        self.commit("An executable tool")
        self.register("Tool")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/tool.py": "VERSION = 1\n"})
        self.git("merge", "-q", "verrun/F001")
        self.assertTrue(self.preview()["execution_ready"])
        tool.chmod(0o644)
        self.commit("Take the executable bit away")
        self.assertIn("src/tool.py", self.refusal("F002"))
        note = self.preview()["ordering_note"]
        self.assertIn("src/tool.py is not as approved in F001, although verrun/F001 is merged", note)
        self.assertIn("old mode 100755\nnew mode 100644", self.inspect(note))

    def test_a_merge_that_left_the_content_out_still_shows_what_is_missing(self):
        """git log has nothing to tell about the file here."""
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        (self.root / "src/other.py").write_text("")
        self.commit("Main goes on")
        self.git("merge", "-q", "--no-edit", "-s", "ours", "verrun/F001")
        note = self.preview()["ordering_note"]
        self.assertIn("src/contract.py is not as approved in F001, although verrun/F001 is merged", note)
        self.assertIn("-VERSION = 1", self.inspect(note))

    def test_uncommitted_content_is_looked_at_and_never_overwritten(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        start, path = self.git("rev-parse", "HEAD"), self.root / "src/contract.py"

        def write():
            path.write_text("VERSION = 'the only copy'\n")

        def stage():
            write()
            self.git("add", "src/contract.py")

        def only_staged():
            stage()
            path.unlink()

        def ignore():
            with (self.root / ".gitignore").open("a") as rules:
                rules.write("src/contract.py\n")
            self.commit("Ignore it")
            write()

        for merged, state, prepare in (
                (False, "??", write), (False, "A ", stage), (False, "AD", only_staged), (False, "!!", ignore),
                (True, " M", write), (True, "M ", stage), (True, "MD", only_staged), (True, " D", path.unlink),
                (True, "D ", lambda: self.git("rm", "-q", "src/contract.py"))):
            with self.subTest(merged=merged, state=state):
                self.git("reset", "-q", "--hard", start)
                self.git("clean", "-qfdx", "src")
                if merged:
                    self.git("merge", "-q", "verrun/F001")
                prepare()
                shown = subprocess.run(["git", "status", "--porcelain", "--ignored", "--", "src/contract.py"],
                                       cwd=self.root, capture_output=True, text=True).stdout
                self.assertEqual(shown[:2], state)
                self.assertIn("Required source from F001 is missing", self.refusal("F002"))
                doc = self.preview()
                self.assertFalse(doc["execution_ready"])
                self.assertEqual(doc["ordering_note"],
                                 "Batch stops at F002: src/contract.py is not as approved in F001, and has "
                                 "uncommitted changes. Next: look at them with "
                                 "git status --ignored -- src/contract.py")
                self.assertIn("src/contract.py", self.inspect(doc["ordering_note"]))

    def test_a_branch_without_the_approved_content_is_not_named_as_its_source(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        start, approved = self.git("rev-parse", "main"), self.git("rev-parse", "verrun/F001")

        def go_on():
            self.git("checkout", "-q", "verrun/F001")
            (self.root / "src/contract.py").write_text("VERSION = 2\n")
            self.commit("Never approved")
            self.git("checkout", "-q", "main")

        def take_out_and_move():
            self.git("merge", "-q", "verrun/F001")
            self.git("rm", "-q", "src/contract.py")
            self.commit("Take it out")
            self.git("branch", "-f", "verrun/F001", "main")

        for name, move, shown in (
                ("never merged, and the branch was moved back", lambda: self.git("branch", "-f", "verrun/F001", "main"),
                 "git apply"),
                ("never merged, and the branch went on", go_on, approved[:10]),
                ("merged and taken out, and the branch moved along", take_out_and_move, approved[:10])):
            with self.subTest(name):
                self.git("reset", "-q", "--hard", start)
                self.git("branch", "-f", "verrun/F001", approved)
                move()
                self.assertIn("Required source from F001 is missing", self.refusal("F002"))
                doc = self.preview()
                self.assertFalse(doc["execution_ready"])
                self.assertEqual(doc["ordering_note"],
                                 "Batch stops at F002: src/contract.py is not as approved in F001, and neither is the "
                                 "branch verrun/F001. Next: see how to bring it in with "
                                 "./verrun status F001")
                self.assertIn(shown, self.inspect(doc["ordering_note"]))

    def test_a_file_that_a_later_part_changed_is_shown_and_the_requirement_is_not_given_up(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.register("Matching", needs=["F001", "F002"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.git("merge", "-q", "verrun/F001")
        self.finish("F002", {"src/contract.py": "VERSION = 2\n", "src/domain.py": "RULES = 1\n"})
        self.git("merge", "-q", "verrun/F002")
        self.assertIn("Required source from F001 is missing or differs: src/contract.py", self.refusal("F003"))

        note = self.preview()["ordering_note"]
        self.assertEqual(note, "Batch stops at F003: src/contract.py is not as approved in F001, although "
                               "verrun/F001 is merged. Next: see what differs with "
                               "git diff verrun/F001 -- src/contract.py")
        shown = self.inspect(note)
        self.assertIn("-VERSION = 1", shown)
        self.assertIn("+VERSION = 2", shown)
        # F002 was approved with the file as it is now, so a task can require that instead.
        self.assertEqual(self.register("Matching by day", needs=["F002"]), "F004")
        self.assertIsNone(self.refusal("F004"))

    def test_parallel_parts_with_release_notes_are_joined_once_both_notes_are_kept(self):
        self.register("Matching")
        self.register("Storage")
        self.register("Service", needs=["F001", "F002"])
        self.finish("F001", {"src/matching.py": "ONE = 1\n", "CHANGELOG.md": LOG.format("- Matching\n")})
        self.finish("F002", {"src/storage.py": "TWO = 2\n", "CHANGELOG.md": LOG.format("- Storage\n")})
        self.git("merge", "-q", "verrun/F001")
        self.assertTrue(self.preview()["ordering_note"].endswith("git merge verrun/F002"))
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("merge", "-q", "verrun/F002")
        note = self.preview()["ordering_note"]
        self.assertTrue(note.endswith("git status --ignored -- CHANGELOG.md"), note)
        self.assertIn("both modified", self.inspect(note))
        for lines in ("- Matching\n- Storage\n", "- Storage\n- Matching\n"):
            with self.subTest(lines=lines):
                (self.root / "CHANGELOG.md").write_text(LOG.format(lines))
                self.commit("Keep both notes")
                self.assertIsNone(self.refusal("F003"))
                self.assertTrue(self.preview()["execution_ready"])
        (self.root / "CHANGELOG.md").write_text(LOG.format("- Storage\n"))
        self.commit("Lose a note")
        self.assertIn("Required source from F001 is missing or differs: CHANGELOG.md", self.refusal("F003"))
        note = self.preview()["ordering_note"]
        self.assertIn("CHANGELOG.md is not as approved in F001, although verrun/F001 is merged", note)
        self.assertIn("-- Matching", self.inspect(note))

    def test_a_file_that_two_parallel_parts_made_alike_does_not_count_as_a_merge(self):
        self.register("Matching")
        self.register("Storage")
        self.register("Service", needs=["F001", "F002"])
        self.finish("F001", {"src/parts/__init__.py": "", "README.md": "# Matching\n", "src/parts/one.py": "ONE = 1\n"})
        self.finish("F002", {"src/parts/__init__.py": "", "README.md": "# Storage\n", "src/parts/two.py": "TWO = 2\n"})
        self.git("merge", "-q", "verrun/F001")
        self.assertIn("Required source from F002 is missing", self.refusal("F003"))
        note = self.preview()["ordering_note"]
        self.assertTrue(note.endswith("git merge verrun/F002"), note)

    def test_a_squash_merge_counts_as_brought_in(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n", "src/rules.py": "RULES = 1\n"})
        self.git("merge", "-q", "--squash", "verrun/F001")
        self.commit("Contract (squashed)")
        self.assertTrue(self.preview()["execution_ready"])

        (self.root / "src/rules.py").unlink()
        self.commit("Take one file out")
        note = self.preview()["ordering_note"]
        self.assertTrue(note.endswith("git merge verrun/F001"), note)
        self.merge(note)
        self.assertTrue(self.preview()["execution_ready"])
        self.git("reset", "-q", "--hard", "HEAD~1")

        (self.root / "src/rules.py").write_text("RULES = 2\n")
        self.commit("Later work")
        note = self.preview()["ordering_note"]
        self.assertIn("src/rules.py is not as approved in F001, and has other changes", note)
        self.assertTrue(note.endswith("git diff verrun/F001 -- src/rules.py"), note)
        self.assertIn("+RULES = 2", self.inspect(note))

        (self.root / "src/contract.py").write_text("VERSION = 2\n")
        self.commit("More later work, so nothing here shows that the part was brought in")
        note = self.preview()["ordering_note"]
        self.assertTrue(note.endswith("git diff verrun/F001 -- src/contract.py src/rules.py"), note)
        self.assertIn("+VERSION = 2", self.inspect(note))
        self.git("branch", "-D", "verrun/F001")
        note = self.preview()["ordering_note"]
        self.assertTrue(note.endswith("./verrun diff F001"), note)
        self.assertIn("+RULES = 1", self.inspect(note))

    def test_a_part_without_a_branch_points_to_its_own_status(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.git("branch", "-D", "verrun/F001")
        note = self.preview()["ordering_note"]
        self.assertIn("there is no branch verrun/F001", note)
        self.assertTrue(note.endswith("./verrun status F001"), note)
        self.assertIn("git apply", self.inspect(note))

    # Unknown is not missing

    def test_the_preview_and_the_engine_give_the_same_answer_about_saved_evidence(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.git("merge", "-q", "verrun/F001")
        self.assertTrue(self.preview()["execution_ready"])
        folder = self.root / ".verrun/local/F001"
        whole = self.saved("F001")
        other = json.loads(json.dumps(whole["approvals"]))
        other["final"]["binding"]["tested"] = "0" * 64
        checkpoint = {"green": {"policy_hash": whole["policy_hash"], "records": whole["gates"]}}
        cases = (("review text changed", {}, "changed", False),
                 ("approval of another candidate", {"approvals": other}, "{}", False),
                 ("no tests recorded", {"gates": []}, "{}", False),
                 ("tests recorded in a reused checkpoint",
                  {"gates": [], "quality_checkpoints": checkpoint}, "{}", True),
                 ("everything restored", {}, "{}", True))
        for name, changes, review, accepted in cases:
            with self.subTest(name):
                (folder / "state.json").write_text(json.dumps({**whole, **changes}))
                (folder / "final-review.json").write_text(review)
                self.assertEqual(self.refusal("F002") is None, accepted, self.refusal("F002"))
                doc = self.preview()
                self.assertEqual(doc["execution_ready"], accepted)
                if not accepted:
                    self.assertEqual(doc["tasks"][0]["missing_source_prerequisites"],
                                     [{"id": "F001", "reason": "evidence_unavailable"}])
                    self.assertEqual(doc["execution_blockers"], ["source_prerequisite_unverified"])
                    self.assertIn("cannot be verified. This does not show that its source is missing",
                                  doc["ordering_note"])
                    self.assertTrue(doc["ordering_note"].endswith(
                        "check the final approval, review, diff and GREEN evidence in .verrun/local/F001"))
                    self.assertNotIn("git merge", doc["ordering_note"])

    def test_an_unreadable_checkout_is_not_reported_as_missing_source(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        with patch.object(batch_queue, "identity", side_effect=OSError("unreadable")):
            doc = self.preview()
        self.assertEqual(doc["tasks"][0]["missing_source_prerequisites"], [{"id": "F001", "reason": "source_unknown"}])
        self.assertIn("this checkout cannot be read, so the source of F001 is not checked", doc["ordering_note"])
        self.assertTrue(doc["ordering_note"].endswith("./verrun check"), doc["ordering_note"])

    def test_a_git_that_cannot_answer_is_not_reported_as_an_unmerged_branch(self):
        """The file is certainly not here as approved. Whether the branch is merged is not known, and it is merged."""
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.git("merge", "-q", "verrun/F001")
        (self.root / "src/other.py").write_text("")
        self.commit("In between")
        lost = self.git("rev-parse", "HEAD")
        (self.root / "src/contract.py").write_text("VERSION = 2\n")
        self.commit("Later work")
        note = ("Batch stops at F002: src/contract.py is not as approved in F001, and Git cannot tell whether "
                "verrun/F001 is merged. Next: see why with git fsck")

        def answer():
            doc = self.preview()
            self.assertEqual([found["reason"] for found in doc["tasks"][0]["missing_source_prerequisites"]],
                             ["unintegrated"])
            self.assertFalse(doc["execution_ready"])
            return doc["ordering_note"]
        self.assertIn("although verrun/F001 is merged", answer())
        read = commit.git
        for failure in (subprocess.TimeoutExpired("git", 60), OSError("no git"), VerrunError("refused")):
            for command in ("status", "for-each-ref", "ls-tree", "merge-base"):
                def refuse(root, *args, **options):
                    if command in args:
                        raise failure
                    return read(root, *args, **options)
                with self.subTest(command=command, failure=failure), patch.object(commit, "git", refuse):
                    self.assertEqual(answer(), note)
        (self.root / ".git/objects" / lost[:2] / lost[2:]).unlink()
        self.assertEqual(answer(), note)
        self.assertIn("missing commit " + lost, self.inspect(note))
        self.edit("F002", requires_source=[])  # ordering alone: no advice on an answer Git did not give
        self.assertNotIn("F001", self.preview()["ordering_note"])

    def test_a_requirement_that_the_registration_does_not_back_up_is_never_ready(self):
        self.register("Contract")
        self.edit("F001", requires_source=["F899"])
        doc = self.preview()
        self.assertFalse(doc["execution_ready"])
        self.assertEqual(doc["ordering_note"], "Batch stops at F001: it requires source from F899, which is not "
                                               "registered. Next: correct .verrun/local/tasks/F001/intake.json")
        self.edit("F001", requires_source=[])
        self.register("Domain", needs=["F001"])
        self.register("Receipts")
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.git("merge", "-q", "verrun/F001")
        self.assertTrue(self.preview()["execution_ready"])
        unlisted = "F001, which is not among its dependencies"
        for changes, cause, reason in (
                ({"dependencies": []}, unlisted, "evidence_unavailable"),
                ({"dependencies": None}, unlisted, "evidence_unavailable"),
                ({"requires_source": ["F001", "F899"]}, "F899, which is not registered", "missing_task"),
                ({"requires_source": ["F002"]}, "F002, which is not among its dependencies", "incomplete_task"),
                ({"requires_source": "F001"}, '"F001", which is not registered', "missing_task"),
                ({"requires_source": {"F001": True}}, '{"F001": true}, which is not registered', "missing_task"),
                ({"requires_source": ["F001", 1]}, '["F001", 1], which is not registered', "missing_task"),
                ({"requires_source": None}, "null, which is not registered", "missing_task"),
                ({"requires_source": 5}, "5, which is not registered", "missing_task")):
            with self.subTest(changes=changes):
                self.edit("F002", **{"dependencies": ["F001"], "requires_source": ["F001"], **changes})
                self.assertRegex(self.refusal("F002"), "cannot be verified|Invalid source requirements")
                doc = self.preview()
                self.assertEqual((doc["first_eligible_id"], doc["execution_ready"]), ("F002", False))
                self.assertEqual(doc["tasks"][0]["missing_source_prerequisites"][-1]["reason"], reason)
                self.assertEqual(doc["ordering_note"],
                                 f"Batch stops at F002: it requires source from {cause}. F003 does not wait for this. "
                                 "Next: correct .verrun/local/tasks/F002/intake.json")
                self.assertEqual(self.text()[-1], "[VERRUN] " + doc["ordering_note"])
        for value in (5, [["F001"]], [None]):
            with self.subTest(dependencies=value):
                self.edit("F002", dependencies=value, requires_source=["F001"])
                doc = self.preview()
                self.assertEqual([task["id"] for task in doc["tasks"] if task["execution_ready"]], ["F003"])
                self.assertIn("F002 · BACKLOG · waiting for", self.text()[0])

    def test_damage_in_the_task_that_waits_neither_stops_the_preview_nor_counts_against_the_finished_part(self):
        self.register("Contract")
        self.register("Receipts", after=["F001"])
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        flow = self.approve_scope("F002", {"src/receipts.py": "WHOLE = 1\n"})
        flow.data["refinement"].pop("test_files")
        flow.state.save()
        for needs, reason in (({}, None), ({"requires_source": ["F001"]}, "unintegrated")):
            with self.subTest(needs=needs):
                self.edit("F002", **needs)
                shown = {task["id"]: task["missing_source_prerequisites"] for task in self.preview()["tasks"]}
                self.assertEqual(shown, {"F002": [{"id": "F001", "reason": reason}] if reason else [],
                                         "F003": [{"id": "F001", "reason": "unintegrated"}]})

    # Ordering alone

    def test_ordering_alone_can_start_but_says_that_the_source_is_still_on_a_branch(self):
        self.register("Contract")
        self.register("Domain", after=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        doc = self.preview()
        self.assertTrue(doc["execution_ready"])
        self.assertEqual(doc["tasks"][0]["missing_source_prerequisites"], [])
        self.assertIn("--depends-on only sets the order", doc["ordering_note"])
        self.assertTrue(doc["ordering_note"].endswith("git merge verrun/F001"), doc["ordering_note"])
        self.merge(doc["ordering_note"])
        self.assertNotIn("F001", self.preview()["ordering_note"])
        (self.root / "src/contract.py").write_text("VERSION = 2\n")
        self.commit("Later work")
        self.assertNotIn("F001", self.preview()["ordering_note"])

    # Repair without losing progress

    def test_a_started_task_is_finished_before_a_merge_that_would_clear_its_approvals(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.register("Receipts")
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.approve_scope("F003", {"src/receipts.py": "WHOLE = 1\n"})
        self.assertIsNone(self.refusal("F003"))
        note = self.preview()["ordering_note"]
        self.assertIn("Next: finish F003 first, because a new commit clears its approvals. Then review", note)
        self.assertNotIn("does not wait", note)
        self.assertTrue(note.endswith("git merge verrun/F001"), note)
        self.merge(note)
        self.assertIn("drifted", self.refusal("F003"))
        self.assertNotIn("finish F003", self.preview()["ordering_note"])

    def test_a_stopped_first_task_is_named_with_the_work_it_shadows(self):
        self.register("Contract")
        self.register("Receipts")
        self.stop("F001", {"src/contract.py": "VERSION = 1\n"})
        note = "Batch stops at F001, which is BLOCKED. F002 does not wait for this. Next: ./verrun status F001"
        self.assertEqual(self.preview()["ordering_note"], note)
        self.assertEqual(self.text()[-1], "[VERRUN] " + note)
        code, out, _ = self.cli("run-all", "--isolated")
        self.assertEqual(code, 2)
        self.assertIn("Batch stopped at F001. Review the interrupted task before resuming", out)

    def test_a_stopped_task_is_named_before_its_missing_source_as_the_run_does(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.git("merge", "-q", "verrun/F001")
        self.stop("F002", {"src/domain.py": "RULES = 1\n"})
        (self.root / "src/contract.py").unlink()
        code, out, err = self.cli("run-all", "--isolated")
        self.assertEqual((code, err), (2, ""))
        self.assertIn("Batch stopped at F002. Review the interrupted task before resuming", out)
        doc = self.preview()
        self.assertFalse(doc["execution_ready"])
        for blocker in ("interrupted_stage", "missing_required_source"):
            self.assertIn(blocker, doc["execution_blockers"])
        self.assertEqual(doc["ordering_note"], "Batch stops at F002, which is BLOCKED. It also lacks verified source "
                                               "from F001. Next: ./verrun status F002")
        self.inspect(doc["ordering_note"])
        self.assertEqual(self.text()[-1], "[VERRUN] " + self.preview()["ordering_note"])
        # Put back before it is resumed, the source costs the stopped task nothing.
        self.git("checkout", "-q", "--", "src/contract.py")
        self.assertIsNone(self.refusal("F002"))
        self.assertIn("baseline", self.saved("F002")["approvals"])

    # Nothing can start

    def test_a_queue_that_cannot_start_names_the_cause_in_both_views(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.register("Matching", needs=["F002"])
        self.register("Receipts", priority="P2")
        files = ".verrun/local/tasks/F001/intake.json"
        cases = (
            ("cycle", {"dependencies": ["F003"], "requires_source": ["F003"]},
             "F001 waits for F003 in a dependency cycle", files,
             ["F001 · BACKLOG · waiting for F003 (cycle)", "F002 · BACKLOG · waiting for F001 (cycle)"]),
            ("missing", {"dependencies": ["F999"], "requires_source": ["F999"]},
             "F001 waits for F999, which is not registered", files,
             ["F001 · BACKLOG · waiting for F999 (not registered)", "F002 · BACKLOG · waiting for F001 ·"]),
            ("filtered", {"dependencies": ["F004"], "requires_source": ["F004"]},
             "F001 waits for F004, which the priority filter leaves out", "without --priority",
             ["F001 · BACKLOG · waiting for F004 (other priority)", "F002 · BACKLOG · waiting for F001 ·"]))
        for name, links, cause, step, lines in cases:
            with self.subTest(name):
                self.edit("F001", **links)
                doc = self.preview("--priority", "P1")
                self.assertIsNone(doc["first_eligible_id"])
                self.assertIn("Nothing can start: " + cause, doc["ordering_note"])
                self.assertTrue(doc["ordering_note"].endswith(step), doc["ordering_note"])
                shown = self.text("--priority", "P1")
                self.assertEqual(shown[-1], "[VERRUN] " + doc["ordering_note"])
                for line in lines:
                    self.assertTrue(any(line in row for row in shown), (line, shown))
                with self.assertRaisesRegex(VerrunError, "Batch has unmet dependencies"):
                    self.cli("run-all", "--isolated", "--priority", "P1")

        self.edit("F001", dependencies=[], requires_source=[])
        self.cli("cancel", "F001")
        doc = self.preview("--priority", "P1")
        self.assertEqual(doc["ordering_note"], "Nothing can start: F002 waits for F001, which is closed without a "
                                               "verified result. Next: see why with ./verrun status F001")
        self.assertIn("Cancelled", self.inspect(doc["ordering_note"]))
        self.assertIn("waiting for F001 (closed)", self.text("--priority", "P1")[0])

    # The short text view

    def test_the_text_view_stays_short_and_gives_the_same_step_as_json(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.register("Receipts")
        plain = ["[VERRUN] Batch preview · F001 · BACKLOG",
                 "[VERRUN] Batch preview · F002 · BACKLOG · waiting for F001 · requires source from F001",
                 "[VERRUN] Batch preview · F003 · BACKLOG"]
        self.assertEqual(self.text(), plain)
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        rows = ["[VERRUN] Batch preview · F002 · BACKLOG · requires source from F001", plain[2]]
        self.assertEqual(self.text(), [
            *rows, "[VERRUN] Batch stops at F002: verrun/F001 is not merged into this checkout, and F002 requires its "
            "approved source. F003 does not wait for this. Next: review the branch and run git merge verrun/F001"])
        self.git("merge", "-q", "--no-edit", "verrun/F001")
        self.assertEqual(self.text(), rows)

    # Large graphs

    def test_a_wide_feature_reads_the_working_tree_and_each_finished_part_once(self):
        self.register("Contract")
        for index in range(12):
            self.register(f"Part {index}", needs=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})
        self.git("merge", "-q", "verrun/F001")
        self.git("branch", "verrun/F013")
        with (patch.object(batch_queue.delivery, "readiness", wraps=batch_queue.delivery.readiness) as tree,
              patch.object(batch_queue.delivery, "archived_candidate",
                           wraps=batch_queue.delivery.archived_candidate) as evidence):
            doc = self.preview()
        self.assertEqual((tree.call_count, evidence.call_count), (1, 1))
        self.assertEqual([task["id"] for task in doc["tasks"] if not task["execution_ready"]], ["F013"])
        self.assertEqual(doc["tasks"][-1]["execution_blockers"], ["delivery_not_ready"])

    def test_a_preview_changes_no_file_and_no_branch(self):
        self.register("Contract")
        self.register("Domain", needs=["F001"])
        self.register("Receipts", after=["F001"])
        self.finish("F001", {"src/contract.py": "VERSION = 1\n"})

        os.utime(self.root / "README.md", (1, 1))  # a git status that takes its optional lock now rewrites the index
        index = self.root / ".git/index"
        before = index.read_bytes()
        kept = self.everything()
        self.preview()
        self.text()
        self.assertEqual(self.everything(), kept)
        self.assertEqual(index.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
