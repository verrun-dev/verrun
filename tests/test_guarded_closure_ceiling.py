"""The files an approval is bound to may shrink but not grow, and no orchestration or terminal code joins them."""
import ast
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import rules
from verrun.invariants import facets

SRC = Path(__file__).resolve().parents[1] / "src/verrun"

# Files hashed into every approval through rules.guarded_sources(). Lower this number when a file leaves the
# closure. Raising it needs a reason in the commit: every added file is one more whose edit sends open tasks
# back to approval. 108: write_access.py joined with the shared write rules, and invariants/ holds the
# walk itself. 105: cli.py, progress.py and terminal_blocks.py are no longer hashed.
# 103: proposal discovery and its helpers left intake. Compiler diagnostics now bind the recorded build evidence.
# One additional named verifier. Preserve the 103-file ceiling for every other import.
CEILING = 103 + 1

# Sequencing, commands, terminal output and project setup. An edit here must never invalidate an approval.
OUTSIDE_FILES = (
    "main.py", "workflow.py", "workflow_context.py", "workflow_implementation.py", "workflow_plan.py",
    "workflow_reviews.py", "workflow_verification.py", "corrections.py", "model_call.py", "views.py",
    "status_views.py", "candidate_views.py", "live_status.py", "ui.py", "display.py", "init_display.py",
    "init_dialog.py", "initialize.py", "onboarding.py", "metrics.py", "diagnostics.py", "suggest.py",
    "discovery.py", "source_links.py", "layer_examples.py",
    "lessons.py", "stop_notes.py", "stop_replay.py", "feature_plan.py",
)
OUTSIDE_PACKAGES = ("workflow_steps/", "task_views/", "cli_commands/", "engine/", "features/")

# Guarded modules import these to print a line, and their text is not hashed. That holds only while they decide
# nothing, which the tests below check. A file joins this list by name in facets.PRESENTATION, never by itself.
PRESENTATION = facets.PRESENTATION


def internal_modules(name):
    """The engine files one file imports, as the closure walk resolves them."""
    found = set()
    for parts in rules.internal_imports((SRC / name).read_bytes(), Path(name).parts[:-1]):
        for end in range(1, len(parts) + 1):
            module = SRC.joinpath(*parts[:end])
            for path in (module / "__init__.py", module.with_suffix(".py")):
                if path.is_file():
                    found.add(path.relative_to(SRC).as_posix())
    return found - {name}


class GuardedClosureCeilingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.closure = set(rules.guarded_sources())

    def test_the_closure_does_not_grow(self):
        self.assertIn("verification/jvm_abi.py", self.closure)
        self.assertLessEqual(
            len(self.closure), CEILING,
            f"{len(self.closure)} files are hashed into every approval, the ceiling is {CEILING}. "
            "Move the new dependency out of the guarded import chain, or raise CEILING with the reason.")

    def test_the_ceiling_follows_the_closure_down(self):
        self.assertEqual(len(self.closure), CEILING,
                         f"The closure shrank to {len(self.closure)} files: lower CEILING to keep the gain.")

    def test_orchestration_commands_and_terminal_views_stay_outside(self):
        inside = sorted(name for name in self.closure
                        if name in OUTSIDE_FILES or name.startswith(OUTSIDE_PACKAGES))
        self.assertEqual(inside, [], "An edit to these files would now invalidate open approvals")

    def test_named_outside_files_exist(self):
        # A renamed file would otherwise pass the test above without being checked.
        missing = [name for name in OUTSIDE_FILES if not (SRC / name).is_file()]
        self.assertEqual(missing, [])

    def test_presentation_helpers_are_the_known_three_and_not_hashed(self):
        self.assertEqual(PRESENTATION, ("cli.py", "progress.py", "terminal_blocks.py"))
        self.assertEqual(self.closure & set(PRESENTATION), set())

    def test_engine_code_a_presentation_helper_imports_is_bound(self):
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder).resolve() / "verrun"
            shutil.copytree(SRC, copy, ignore=shutil.ignore_patterns("__pycache__"))
            (copy / "newcomer.py").write_text("VALUE = 1\n")
            with (copy / "progress.py").open("a") as stream:
                stream.write("\nfrom . import newcomer\n")
            self.assertEqual(set(rules.guarded_sources(copy)) - self.closure, {"newcomer.py"})

    def test_presentation_helpers_decide_nothing(self):
        for name in PRESENTATION:
            with self.subTest(module=name):
                tree = ast.parse((SRC / name).read_text())
                stops = [node.lineno for node in ast.walk(tree)
                         if isinstance(node, ast.Raise)
                         or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                             and node.func.id.startswith("require"))]
                self.assertEqual(stops, [], f"{name} raises or requires: it is no longer presentation only")
                self.assertLessEqual(internal_modules(name), set(PRESENTATION),
                                     f"{name} imports engine code beyond the presentation helpers")
                imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                            if isinstance(node, ast.Import) for alias in node.names}
                imported |= {node.module.split(".")[0] for node in ast.walk(tree)
                             if isinstance(node, ast.ImportFrom) and node.module and not node.level}
                self.assertFalse(imported & {"subprocess", "socket", "urllib", "http"},
                                 f"{name} starts processes or opens connections")


if __name__ == "__main__":
    unittest.main()
