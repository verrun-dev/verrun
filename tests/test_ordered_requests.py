"""Exercise the short commands with a real Git checkout and fixed planner replies."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import main as app
from verrun.core import Blocked
from verrun.features import funnel, runner


def proposal(count, width=1, *, linked=True):
    parts = []
    for i in range(count):
        files = [f"src/group{i}/calc{j}.py" for j in range(width)]
        test = f"tests/test_group{i}.py"
        parts.append(dict(title=f"Move group {i}", requirements=["R1"], depends_on=[i] if i and linked else [],
                          implementation_files=files, test_files=[test], deletes=[], problem="Repeated sums.",
                          current="Two copies.", desired="One calculation.", constraints="Keep the public API.",
                          out_of_scope="Other features.", risk="normal",
                          criteria=[dict(result="Same total.", evidence=test)]))
    return dict(requirements=[dict(id="R1", text="Keep totals")], assumptions=[], scaffold=None, parts=parts)


class RequestTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home), GIT_CONFIG_NOSYSTEM="1",
                                     GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(home)))
        root = home / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.root = root
        self.enterContext(chdir(root))
        for cmd in (["init", "-qb", "main"], ["add", "-A"],
                    ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"]):
            subprocess.check_call(["git", *cmd])
        Path(".verrun/verrun.local.toml").write_text("[verrun]\nsubscription_confirmed = true\n")
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(app, "at_terminal", return_value=True))
        self.enterContext(patch.object(app.ui, "in_ci", return_value=False))
        self.enterContext(patch.object(app, "terminal_answer", return_value="yes"))
        self.enterContext(patch.object(funnel.Providers, "invoke", side_effect=AssertionError("no models")))
        self.calls = self.enterContext(patch.object(funnel, "_call"))
        self.run = self.enterContext(patch.object(runner, "run", return_value=0))
        Path("SPEC.md").write_text("## Fase 1: Beregning\n## Fase 2: Bruker koden fra fase 1.\n")

    def test_short_dependent_request_stays_split_after_two_planning_mistakes(self):
        self.calls.side_effect = [proposal(1), proposal(2, linked=False), proposal(2)]
        self.assertEqual(app.main(["feature", "SPEC.md"], self.root), 0)
        self.assertEqual(self.calls.call_count, 3)
        self.assertIn("milestone", self.calls.call_args_list[1].kwargs["prompt"])
        parts = self.run.call_args.args[4]["parts"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[1]["requires_source"], ["F001"])

    def test_three_milestones_cannot_be_collapsed_to_two(self):
        with Path("SPEC.md").open("a") as f:
            f.write("## Fase 3: Bygger på fase 2.\n")
        self.calls.side_effect = [proposal(2) for _ in range(3)]
        with self.assertRaisesRegex(Blocked, "milestone") as stopped:
            app.main(["feature", "SPEC.md"], self.root)
        self.assertIn("earlier milestone", str(stopped.exception))
        self.assertIn("No task was started", str(stopped.exception))
        self.assertEqual(self.calls.call_count, 3)
        self.run.assert_not_called()

    def test_expanding_a_milestone_must_retain_the_requested_dependency_chain(self):
        with Path("SPEC.md").open("a") as f:
            f.write("## Fase 3: Bygger på fase 2.\n")
        fork = proposal(4)
        fork["parts"][2]["depends_on"] = [1]
        fork["parts"][3]["depends_on"] = [1]
        self.calls.side_effect = [fork, proposal(4)]
        self.assertEqual(app.main(["refactor", "SPEC.md"], self.root), 0)
        self.assertEqual(self.calls.call_count, 2)
        self.assertEqual(len(self.run.call_args.args[4]["parts"]), 4)

    def test_sixty_files_and_six_groups_with_no_flags(self):
        Path("SPEC.md").write_text("Remove duplication across six modules and 60 files. Keep behavior.")
        self.calls.return_value = proposal(6, width=9)
        self.assertEqual(app.main(["refactor", "SPEC.md"], self.root), 0)
        self.assertIn("refactor", self.calls.call_args.kwargs["prompt"].lower())
        self.assertEqual(self.run.call_args.args[2].kind, "refactor")
        self.assertEqual(len(self.run.call_args.kwargs["specs"]), 6)
        parts = self.run.call_args.args[4]["parts"]
        self.assertEqual(sum(len(p["test_files"]) + len(p["implementation_files"]) for p in parts), 60)
        self.assertEqual(parts[-1]["requires_source"], ["F005"])
        self.assertEqual(self.calls.call_count, 1)
