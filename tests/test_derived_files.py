"""A project names the files one of its own commands writes, and the GREEN build adds them to the candidate.

The project is a copy of the fixture in fixtures/python-project with a small script of its own, written by each
test into the copy, that writes a text file below one folder from a source file. The fixture folder itself stays
unchanged. Every process is real: Git, python3 and the script. The models are the fakes of test_python_project.py.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_classification
import test_python_project as project
from verrun import main as app, views
from verrun.core import VerrunError, check_programs, json_sha, load_config
from verrun.intake import validate_scope
from verrun.quality import Quality
from verrun.rules import writer_edits
from verrun.workflow import Workflow

MARK = "[F087 regression]"
GEN, OUT = "tests/gen.py", "src/generated/calc.txt"
PRODUCTION, TEST, BUG, FIX = project.PRODUCTION, project.TEST, project.BUG, project.FIX
NOTE = "    return a - b  # note\n"
# A credential-shaped value, only put together when the test runs.
VALUE = "s" + "k-" + "Q" * 16

HEAD = ("import os\nimport sys\nfrom pathlib import Path\n\n"
        "source = Path('src/calc.py').read_text()\nPath('src/generated').mkdir(exist_ok=True)\n")
# The return line of add, as the derived file.
ADD = HEAD + ("line = next(t.strip() for t in source.splitlines() if t.strip().startswith('return a'))\n"
              "Path('src/generated/calc.txt').write_text(line + '\\n')\n")
# How many notes the source holds: 0 in the approved source.
NOTES = HEAD + "Path('src/generated/calc.txt').write_text('notes: %d\\n' % source.count('# note'))\n"
SECRET = "value = 's' + 'k-' + 'Q' * 16\n"
TABLE = "from pathlib import Path\nPath('tests/table').mkdir(exist_ok=True)\nPath('tests/table/b.txt').write_text('table\\n')\n"


def entry(**changes):
    """One [[quality.derived]] table. A value of None leaves the setting out."""
    fields = {"name": "GEN", "argv": ["python3", "-B", GEN], "paths": ["src/generated/"], **changes}
    lines = ["", "[[quality.derived]]"] + [f"{key} = {json.dumps(value)}" for key, value in fields.items()
                                          if value is not None]
    return "\n".join(lines) + "\n"


def configure(root, entries, documentation=None):
    settings = root / ".verrun/verrun.toml"
    text = settings.read_text().replace("\n[workspace]", "".join(entries) + "\n[workspace]")
    if documentation is not None:
        text = text.replace("documentation_directories = []", f"documentation_directories = {json.dumps(documentation)}")
    settings.write_text(text)
    return settings


class Staged(project.Models):
    """The fake models, with the change of each implement and correct call given in order."""

    def __init__(self, steps):
        super().__init__()
        self.steps = list(steps)

    def invoke(self, role, model, prompt, cwd, schema):
        found = super().invoke(role, model, prompt, cwd, schema)
        if self.stages[-1] in {"implement", "correct"} and self.steps:
            before, after = self.steps.pop(0)
            found.data["changes"] = [{"path": PRODUCTION, "before": before, "after": after}]
        return found


class DerivedProject(project.PythonProject):
    def setUp(self):
        super().setUp()
        self.confirmed = []

    def cli(self, *argv, answer=True):
        def build(root, cfg, task, state, args):
            quality = Quality(cfg, root / cfg["verrun"]["local_directory"] / "cache/checks")
            return Workflow(root, cfg, task, state, self.models, quality)

        out = StringIO()
        with patch("verrun.main.flow_for", side_effect=build), \
                patch("verrun.main.terminal_confirm", return_value=answer) as confirm, \
                patch("verrun.main.model_confirm", return_value=True), \
                patch("verrun.main.terminal_answer", return_value="y\n"), \
                patch("verrun.main.at_terminal", return_value=False), redirect_stdout(out), redirect_stderr(out):
            code = app.main(list(argv), self.root)
        self.confirmed += [str(call) for call in confirm.call_args_list]
        return code, out.getvalue()

    def prepare(self, scripts, *entries, steps=None):
        for name, text in scripts.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        configure(self.root, entries or [entry()])
        if steps:
            self.models = Staged(steps)
        self.git("add", "-A")
        self.git("commit", "-qm", "a file the project's own command writes")
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")

    def completed(self):
        output = self.ok("run", "F001")
        self.assertEqual(self.state()["stage"], "COMPLETED", f"{MARK} {output}")
        return self.state(), output

    def stopped(self):
        code, output = self.cli("run", "F001")
        state = self.state()
        self.assertNotEqual(code, 0, f"{MARK} {output}")
        self.assertNotEqual(state["stage"], "COMPLETED", f"{MARK} {output}")
        self.assertNotIn("final-review", self.models.stages, f"{MARK} nothing that stopped is reviewed")
        notes = "\n".join(str(event.get("note", "")) for event in state["events"])
        return state, output + "\n" + notes

    def names(self, state):
        return [gate["gate"] for gate in state["gates"]]


class WholeFlowTest(DerivedProject):
    def test_the_derived_file_follows_the_change_into_the_hash_the_diff_the_displays_and_the_commit(self):
        self.prepare({GEN: ADD})
        before = self.git("rev-parse", "HEAD")
        state, _ = self.completed()
        self.assertEqual(state["edits"].get(OUT), "return a + b\n", f"{MARK} the derived file is in the candidate")
        self.assertEqual(state.get("derived"), {OUT: "GEN"}, f"{MARK} the task stores the entry that wrote it")
        writer = {path: text for path, text in state["edits"].items() if path != OUT}
        self.assertEqual(sorted(writer), [PRODUCTION, TEST], f"{MARK} the writers changed their own files only")
        self.assertNotEqual(state["verified_candidate"],
                            json_sha({"baseline": state["baseline"]["fingerprint"], "edits": writer}),
                            f"{MARK} the candidate hash covers the derived file")
        names = self.names(state)
        self.assertIn("GEN", names, f"{MARK} the derived command ran as a GREEN check")
        self.assertLess(names.index("TEST-RED"), names.index("GEN"), f"{MARK} RED runs no derived command")
        self.assertTrue(all(gate["passed"] for gate in state["gates"] if gate["gate"] == "GEN"), MARK)

        self.assertIn(OUT, self.ok("diff", "F001"), f"{MARK} the candidate diff holds the derived file")
        line = "Written by GEN (derived):"
        self.assertTrue(any(line in text and OUT in text for text in self.confirmed),
                        f"{MARK} the final approval lists it under the entry: {self.confirmed}")
        shown = self.ok("show", "F001")
        self.assertIn(line, shown, f"{MARK} verrun show names the entry")
        self.assertLess(shown.index(PRODUCTION), shown.index(line), f"{MARK} the writer files come first")
        self.assertGreater(shown.rindex(OUT), shown.index(line), f"{MARK} the derived file is under its entry")
        report = self.ok("report", "F001")
        self.assertIn("Derived files (GEN)", report, f"{MARK} the report lists them the same way")
        self.assertIn(OUT, report, MARK)

        self.assertIn("Committed ", self.ok("commit", "F001"))
        self.assertIn("Completed, committed on verrun/F001", self.ok("show", "F001"))
        self.assertEqual(self.git("show", f"verrun/F001:{OUT}"), "return a + b", f"{MARK} the commit holds it")
        self.assertIn(OUT, self.git("diff", "--name-only", before, "verrun/F001").splitlines(), MARK)
        self.assertIn("Derived by GEN", self.git("log", "-1", "--format=%B", "verrun/F001"),
                      f"{MARK} the commit message names the entry")

    def test_a_later_build_replaces_the_derived_file(self):
        self.prepare({GEN: NOTES, OUT: "notes: 0\n"},
                     steps=[(BUG, NOTE), (NOTE, "    return a + b  # note  # note\n")])
        state, _ = self.completed()
        self.assertIn("correct", self.models.stages, "setup: a second GREEN build ran")
        self.assertEqual(state["edits"].get(OUT), "notes: 2\n", f"{MARK} the content of the last build")
        self.assertEqual(state.get("derived"), {OUT: "GEN"}, MARK)

    def test_a_derived_file_the_last_build_leaves_as_the_baseline_has_it_is_dropped(self):
        self.prepare({GEN: NOTES, OUT: "notes: 0\n"}, steps=[(BUG, NOTE), (NOTE, FIX)])
        state, _ = self.completed()
        self.assertIn("correct", self.models.stages, "setup: a second GREEN build ran")
        self.assertNotIn(OUT, state["edits"], f"{MARK} a file equal to the baseline is no longer in the candidate")
        self.assertFalse(state.get("derived"), f"{MARK} and no longer listed as derived")
        self.assertEqual(sorted(state["edits"]), [PRODUCTION, TEST], MARK)

    def test_entries_run_in_the_order_written_before_the_whitespace_checks_and_the_first_check(self):
        first = HEAD + "Path('src/generated/a.txt').write_text('first\\n')\n"
        second = ("from pathlib import Path\nfirst = Path('src/generated/a.txt').read_text()\n"
                  "Path('tests/table').mkdir(exist_ok=True)\nPath('tests/table/b.txt').write_text('after: ' + first)\n")
        self.prepare({"tests/first.py": first, "tests/second.py": second},
                     entry(name="FIRST", argv=["python3", "-B", "tests/first.py"]),
                     entry(name="SECOND", argv=["python3", "-B", "tests/second.py"], paths=["tests/table/"]))
        state, _ = self.completed()
        self.assertEqual(state["edits"].get("tests/table/b.txt"), "after: first\n", f"{MARK} FIRST ran before SECOND")
        self.assertEqual(state.get("derived"), {"src/generated/a.txt": "FIRST", "tests/table/b.txt": "SECOND"}, MARK)
        names = self.names(state)
        whitespace = min(index for index, name in enumerate(names) if name.startswith("DIFF-"))
        self.assertLess(names.index("TEST-RED"), names.index("FIRST"), MARK)
        self.assertLess(names.index("FIRST"), names.index("SECOND"), MARK)
        self.assertLess(names.index("SECOND"), whitespace, f"{MARK} before the whitespace checks")
        self.assertLess(whitespace, names.index("UNITTEST"), MARK)

    def test_a_failing_command_is_a_failed_check_under_its_name_and_its_output_goes_to_the_correction(self):
        failing = ADD + "if 'a + b' in source:\n    print('gen: the table has no row for plus')\n    sys.exit(3)\n"
        self.prepare({GEN: failing})
        state, text = self.stopped()
        self.assertNotIn("outside build outputs", text, f"{MARK} a write below its own paths is no stray write")
        records = [gate for gate in state["gates"] if gate["gate"] == "GEN"]
        self.assertTrue(records, f"{MARK} {text}")
        self.assertEqual((records[0]["passed"], records[0]["exit_code"]), (False, 3), MARK)
        after = [gate for gate in state["gates"] if gate["gate"] == "UNITTEST"]
        self.assertTrue(after and all(not gate["passed"] and gate.get("reason") == "GEN failed first" for gate in after),
                        f"{MARK} the checks after it are not run: {after}")
        self.assertIn("correct", self.models.stages, MARK)
        self.assertIn("gen: the table has no row for plus", self.models.prompts["correct"],
                      f"{MARK} its output goes to the correction")
        self.assertNotIn(OUT, state["edits"], f"{MARK} a failed derive leaves no derived file")
        self.assertFalse(state.get("derived"), MARK)

    def test_a_new_empty_file_and_a_line_ending_change_appear_in_the_diff(self):
        generator = HEAD + ("Path('src/generated/calc.txt').write_bytes(b'line\\n')\n"
                            "Path('src/generated/empty.txt').touch()\n")
        original = "line\rnext\n"
        self.prepare({GEN: generator, OUT: original})
        state, _ = self.completed()
        diff = (self.root / ".verrun/local/F001/candidate.diff").read_bytes()
        self.assertIn(b"-line\rnext\n+line\n", diff)
        empty = "src/generated/empty.txt"
        self.assertEqual(state["edits"][empty], "")
        self.assertIn({"path": empty, "added": 0, "removed": 0, "new": True}, views.changes(diff.decode()))
        self.assertTrue(any(empty in item for item in self.confirmed))
        self.git("apply", "--check", ".verrun/local/F001/candidate.diff")

    def test_an_untouched_binary_file_does_not_block_text_generation(self):
        binary = self.root / "src/generated/other.bin"
        binary.parent.mkdir()
        binary.write_bytes(b"\x00\xff")
        self.prepare({GEN: ADD})
        state, _ = self.completed()
        self.assertEqual(state["derived"], {OUT: "GEN"})

    def test_a_build_folder_inside_a_derived_folder_is_left_out(self):
        cached = ADD + ("Path('src/generated/__pycache__').mkdir(exist_ok=True)\n"
                        "Path('src/generated/__pycache__/cache.txt').write_text('build output\\n')\n")
        self.prepare({GEN: cached})
        state, _ = self.completed()
        self.assertEqual(state.get("derived"), {OUT: "GEN"}, f"{MARK} only the derived file is taken")
        self.assertFalse([path for path in state["edits"] if "__pycache__" in path], MARK)

    def test_a_project_without_the_setting_behaves_as_today(self):
        self.git("commit", "-q", "--allow-empty", "-m", "nothing derived")
        self.ok("new", "bug", "add subtracts instead of adding")
        self.ok("refine", "F001")
        before = self.git("rev-parse", "HEAD")
        state, _ = self.completed()
        self.assertEqual([name for name in self.names(state) if not name.startswith("DIFF-")], ["TEST-RED", "UNITTEST"],
                         MARK)
        self.assertFalse(state.get("derived"), MARK)
        self.assertEqual(state["verified_candidate"],
                         json_sha({"baseline": state["baseline"]["fingerprint"], "edits": state["edits"]}),
                         f"{MARK} the candidate hash is the one of today")
        cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        self.assertNotIn("derived", cfg["quality"], f"{MARK} no default is added to the policy")
        self.assertEqual(check_programs(cfg["quality"]), ["python3"], MARK)
        self.assertIn("Committed ", self.ok("commit", "F001"))
        self.assertEqual(sorted(self.git("diff", "--name-only", before, "verrun/F001").splitlines()), [PRODUCTION, TEST],
                         MARK)


class StopTest(DerivedProject):
    """What a derived command leaves that stops the task with a message that says which file and why."""

    def test_a_write_outside_the_entry_paths_stops_the_task(self):
        stray = ADD + "Path('stray.txt').write_text('left behind\\n')\n"
        stolen = ADD + "Path('tests/table').mkdir(exist_ok=True)\nPath('tests/table/x.txt').write_text('taken\\n')\n"
        cases = {"a file beside the paths": ({GEN: stray}, [entry()]),
                 "a file beside the paths, then another exit code": ({GEN: stray + "sys.exit(3)\n"}, [entry()]),
                 "a file in another entry's paths": (
                     {GEN: stolen, "tests/table_gen.py": TABLE},
                     [entry(), entry(name="TABLE", argv=["python3", "-B", "tests/table_gen.py"], paths=["tests/table/"])])}
        for name, (scripts, entries) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.prepare(scripts, *entries)
                state, text = self.stopped()
                self.assertIn("outside", text, f"{MARK} {text}")
                self.assertNotIn("stray.txt", state["edits"], MARK)
                self.assertNotIn("tests/table/x.txt", state["edits"], MARK)
                self.assertFalse((self.root / "stray.txt").exists(), f"{MARK} the owner's checkout is untouched")
                self.doCleanups()

    def test_an_extra_occurrence_of_an_approved_line_is_checked(self):
        generator = HEAD + ("output = Path('src/generated/calc.txt')\n"
                            "output.write_text(output.read_text() * 2)\n")
        self.prepare({GEN: generator, OUT: "key = " + VALUE + "\n"})
        state, text = self.stopped()
        self.assertIn(f"Credential-shaped added line: {OUT}:2", text)
        self.assertNotIn(VALUE, text)
        self.assertNotIn(OUT, state["edits"])

    def test_the_whole_baseline_must_remain_unchanged(self):
        generator = ADD + ("baseline = Path('../baseline')\n"
                           "(baseline / 'src/calc.py').write_text('changed in the copy')\n"
                           "(baseline / 'unexpected.txt').touch()\n")
        self.prepare({GEN: generator})
        state, text = self.stopped()
        self.assertIn("Derived command GEN changed the approved baseline copy", text)
        self.assertNotIn(OUT, state["edits"])

    def test_an_entry_cannot_change_contents_or_modes_outside_its_paths(self):
        for operation in (
            """path = Path('src/calc.py')
timestamps = path.stat()
source = path.read_bytes()
path.write_bytes(bytes([source[0] ^ 1]) + source[1:])
os.utime(path, ns=(timestamps.st_atime_ns, timestamps.st_mtime_ns))
""",
            # A fixed 0700 can already be the current mode under a private umask.
            "folder = Path('src')\nfolder.chmod((folder.stat().st_mode & 0o777) ^ 0o040)\n",
        ):
            with self.subTest(operation=operation):
                self.setUp()
                self.prepare({GEN: ADD + operation})
                _, text = self.stopped()
                self.assertIn("Derived command GEN wrote outside its paths", text)
                self.doCleanups()

    def test_a_failed_command_reports_a_file_replaced_by_a_directory(self):
        generator = ADD + ("output = Path('src/generated/calc.txt')\n"
                           "output.unlink()\noutput.mkdir()\nsys.exit(3)\n")
        self.prepare({GEN: generator, OUT: "old\n"})
        _, text = self.stopped()
        self.assertIn(f"derived GEN removed {OUT}", text)

    def test_a_blocked_second_build_drops_the_previous_outputs(self):
        generator = NOTES + "if '# note' not in source:\n    Path('side.txt').touch()\n"
        self.prepare({GEN: generator, OUT: "notes: 0\n"}, steps=[(BUG, NOTE), (NOTE, FIX)])
        state, text = self.stopped()
        self.assertIn("Derived command GEN wrote outside its paths", text)
        self.assertIn("correct", self.models.stages)
        self.assertNotIn(OUT, state["edits"])
        self.assertFalse(state.get("derived"))

    def test_a_failed_command_cannot_leave_an_invalid_repository_name(self):
        generator = HEAD + "Path('src/generated/.env-local').touch()\nsys.exit(3)\n"
        self.prepare({GEN: generator})
        _, text = self.stopped()
        self.assertIn("A derived GEN file name is not a permitted repository path", text)
        self.assertNotIn(".env-local", text)

    def test_a_removed_file_stops_the_task(self):
        self.prepare({GEN: ADD + "os.remove('src/generated/old.txt')\n", "src/generated/old.txt": "old\n"})
        _, text = self.stopped()
        self.assertIn("derived GEN removed src/generated/old.txt", text, f"{MARK} {text}")

    def test_a_file_that_is_not_text_stops_the_task(self):
        self.prepare({GEN: HEAD + "Path('src/generated/calc.txt').write_bytes(bytes([255, 254, 250, 10]))\n"})
        state, text = self.stopped()
        self.assertIn(OUT, text, f"{MARK} {text}")
        self.assertTrue("text" in text.lower() or "utf-8" in text.lower(), f"{MARK} it says why: {text}")
        self.assertNotIn(OUT, state["edits"], MARK)

    def test_a_symlink_below_the_paths_stops_the_task_and_its_target_is_not_copied(self):
        self.prepare({GEN: HEAD + "os.symlink('../calc.py', 'src/generated/calc.txt')\n"})
        state, text = self.stopped()
        self.assertIn("not a text file", text, f"{MARK} {text}")
        self.assertIn(OUT, text, MARK)
        self.assertNotIn(OUT, state["edits"], MARK)

    def test_a_credential_shaped_line_stops_the_task_without_the_value_in_any_message(self):
        self.prepare({GEN: HEAD + SECRET + "Path('src/generated/calc.txt').write_text('key = ' + value + '\\n')\n"})
        state, text = self.stopped()
        self.assertIn(f"{OUT}:1", text, f"{MARK} {text}")
        self.assertIn("GEN", text, MARK)
        self.assertNotIn(VALUE, text, f"{MARK} the message never holds the value")
        self.assertNotIn(VALUE, json.dumps(state), f"{MARK} nor the saved state or its gate records")
        self.assertNotIn(OUT, state["edits"], MARK)

    def test_a_credential_shaped_file_name_stops_the_task_without_repeating_the_name(self):
        self.prepare({GEN: HEAD + SECRET + "Path('src/generated/' + value + '.txt').write_text('plain\\n')\n"})
        state, text = self.stopped()
        self.assertIn("credential-shaped", text, f"{MARK} {text}")
        self.assertNotIn(VALUE, text, f"{MARK} the name is not repeated")
        self.assertNotIn(VALUE, json.dumps(state), MARK)

    def test_a_hard_link_to_a_file_outside_the_candidate_is_held_to_the_same_rules_and_changes_nothing_there(self):
        outside = self.root.parent / "outside.txt"
        outside.write_text("key = " + VALUE + "\n")
        linked = HEAD + "os.link(sys.argv[1], 'src/generated/calc.txt')\n"
        self.prepare({GEN: linked}, entry(argv=["python3", "-B", GEN, str(outside)]))
        state, text = self.stopped()
        self.assertIn(OUT, text, f"{MARK} {text}")
        self.assertNotIn(VALUE, text, f"{MARK} the linked content is checked like any derived file")
        self.assertNotIn(OUT, state["edits"], MARK)
        self.assertEqual(outside.read_text(), "key = " + VALUE + "\n", f"{MARK} the file outside is unchanged")
        self.assertEqual(self.git("status", "--porcelain"), "", f"{MARK} the owner's checkout is untouched")


class RefusalTest(unittest.TestCase):
    """No writer writes below a derived path."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "calc"
        shutil.copytree(project.FIXTURE, self.root, ignore=shutil.ignore_patterns("build", "__pycache__", "local"))
        self.settings = self.root / ".verrun/verrun.toml"
        self.original = self.settings.read_text()

    def load(self, *entries):
        self.settings.write_text(self.original)
        configure(self.root, entries)
        return load_config(self.settings, include_local=False)

    def test_a_scope_that_names_a_derived_file_is_refused_with_the_entry_name(self):
        derived = entry(paths=["src/generated/", "tests/golden/"])
        for name, (tests, production) in {"implementation_files": ([TEST], ["src/generated/table.py"]),
                                          "test_files": (["tests/golden/test_gold.py"], [PRODUCTION])}.items():
            with self.subTest(name):
                detail = test_classification.scope(tests, production)
                validate_scope(self.root, self.load(), detail)  # the same scope without the setting
                with self.assertRaises(VerrunError) as caught:
                    validate_scope(self.root, self.load(derived), detail)
                self.assertIn("GEN", str(caught.exception), f"{MARK} the message names the derived entry")

    def test_a_proposed_edit_of_a_derived_file_is_refused_with_the_entry_name(self):
        changes = [{"path": OUT, "before": "", "after": "typed by a writer\n"}]
        flow = SimpleNamespace(root=self.root, cfg=self.load(entry()))
        with self.assertRaises(VerrunError) as caught:
            Workflow.refuse_unsafe_changes(flow, changes, [OUT])
        self.assertIn("GEN", str(caught.exception), f"{MARK} {caught.exception}")
        self.assertNotIn("not a file approved", str(caught.exception), f"{MARK} the derived entry is what it says")

    def test_the_writer_edits_leave_the_derived_files_out(self):
        edits = {PRODUCTION: "def add(a, b):\n    return a + b\n", OUT: "return a + b\n"}
        self.assertEqual(writer_edits({"edits": edits, "derived": {OUT: "GEN"}}), {PRODUCTION: edits[PRODUCTION]}, MARK)
        self.assertEqual(writer_edits({"edits": edits}), edits, f"{MARK} without derived files they are all edits")
        self.assertFalse(writer_edits({"edits": {OUT: "x\n"}, "derived": {OUT: "GEN"}}),
                         f"{MARK} a task with derived edits alone has no candidate")

    def test_derived_only_edits_are_not_a_candidate(self):
        flow = SimpleNamespace(data={"edits": {OUT: "x"}, "derived": {OUT: "GEN"}})
        self.assertIsNone(views.candidate(flow))

    def test_check_programs_lists_a_derived_program_by_name_and_not_a_script(self):
        quality = {"checks": [{"name": "UNITTEST", "argv": ["python3", "-m", "unittest"]}],
                   "red": {"argv": ["python3", "-m", "unittest"]}}
        self.assertEqual(check_programs(dict(quality)), ["python3"], f"{MARK} the old list without the setting")
        quality["derived"] = [{"name": "FORMAT", "argv": ["formatter", "--write"], "paths": ["src/"]},
                              {"name": "GEN", "argv": ["./tests/gen.py"], "paths": ["src/generated/"]}]
        self.assertEqual(check_programs(quality), ["python3", "formatter"], MARK)


class SettingsTest(RefusalTest):
    """A settings file with a broken [[quality.derived]] entry is refused when it is read."""

    def refused(self, entries, documentation=None):
        self.settings.write_text(self.original)
        configure(self.root, entries, documentation)
        with self.assertRaises(VerrunError) as caught:
            load_config(self.settings, include_local=False)
        return str(caught.exception)

    def test_a_valid_entry_is_read(self):
        cfg = self.load(entry())
        self.assertEqual([item["name"] for item in cfg["quality"]["derived"]], ["GEN"], MARK)

    def test_an_exact_documentation_file_cannot_be_claimed_as_a_folder(self):
        self.original = self.original.replace('documentation_files = ["README.md"]',
                                              'documentation_files = ["src/manual.md"]')
        message = self.refused([entry(paths=["src/manual.md/"])])
        self.assertIn("is a documentation file", message)

    def test_each_broken_entry_is_refused_with_the_entry_and_the_setting(self):
        table = entry(name="TABLE", paths=["src/generated/table.txt"])
        cases = {
            "a path outside [workspace]": ([entry(paths=["generated/"])], None, ("GEN",), "paths"),
            "a path in a build folder": ([entry(paths=["src/build/"])], None, ("GEN",), "paths"),
            "a path in a documentation folder": ([entry(paths=["src/docs/"])], ["src/docs"], ("GEN",), "paths"),
            "a path in a wildcard documentation folder": ([entry(paths=["tests/manual/"])], ["*/manual"], ("GEN",),
                                                          "paths"),
            "a documentation file": ([entry(paths=["README.md"])], None, ("GEN",), "paths"),
            "paths that overlap in one entry": ([entry(paths=["src/generated/", "src/generated/calc.txt"])], None,
                                                ("GEN",), "paths"),
            "a file and a directory with the same name": (
                [entry(paths=["src/generated", "src/generated/"])], None, ("GEN",), "paths"),
            "paths that overlap across entries": ([entry(), table], None, ("GEN", "TABLE"), "paths"),
            "a path that holds the script it runs": ([entry(argv=["./tests/gen.py"], paths=["tests/"])], None, ("GEN",),
                                                     "paths"),
            "a repeated name": ([entry(), entry(paths=["tests/golden/"])], None, ("GEN",), "name"),
            "the name of a check": ([entry(name="UNITTEST")], None, ("UNITTEST",), "name"),
            "a whitespace check name": ([entry(name="DIFF-GEN")], None, ("DIFF-GEN",), "name"),
            "a RED gate name": ([entry(name="GEN-RED")], None, ("GEN-RED",), "name"),
            "a shell line": ([entry(argv="python3 -B tests/gen.py")], None, ("GEN",), "argv"),
            "a program outside the repository": ([entry(argv=["/opt/tools/gen"])], None, ("GEN",), "argv"),
            "empty paths": ([entry(paths=[])], None, ("GEN",), "paths"),
            "paths that are not a list": ([entry(paths="src/generated/")], None, ("GEN",), "paths"),
            "a missing setting": ([entry(paths=None)], None, ("GEN",), "paths"),
            "an unknown setting": ([entry(shell=True)], None, ("GEN",), "shell"),
        }
        for name, (entries, documentation, entries_named, setting) in cases.items():
            with self.subTest(name):
                message = self.refused(entries, documentation)
                self.assertTrue(any(named in message for named in entries_named),
                                f"{MARK} the message names the entry: {message}")
                self.assertIn(setting, message, f"{MARK} and the setting: {message}")


if __name__ == "__main__":
    unittest.main()
