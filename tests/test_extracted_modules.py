"""The modules taken out of workflow.py import neither workflow nor main.

workflow.py imports them and gives their names again, so an import the other way would be a cycle. The import
statements are read from the source with ast: the engine is never imported, and an import inside a function is
found like one at the top of the file.
"""
import ast
from pathlib import Path
import unittest

PACKAGE = "verrun"
SOURCE = Path(__file__).resolve().parents[1] / "src" / PACKAGE
EXTRACTED = ("finding_routing.py", "log_safety.py", "scope_users.py")
FORBIDDEN = (f"{PACKAGE}.workflow", f"{PACKAGE}.main")


def imported(source, package=PACKAGE):
    """The absolute names of every module the source imports, anywhere in it, for a module directly in the package.

    `from a import b` gives both a and a.b, since b may be a module. An alias changes nothing: the name that is
    imported counts, not the name it is bound to."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = package.split(".")
            parts = parts[:len(parts) - node.level + 1] if node.level else []
            base = ".".join([*parts, *([node.module] if node.module else [])])
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def forbidden(source):
    """The imports of the source that are workflow or main, or something inside one of them, sorted."""
    return sorted(name for name in imported(source)
                  if any(name == module or name.startswith(module + ".") for module in FORBIDDEN))


class ExtractedModules(unittest.TestCase):
    def test_every_import_form_of_workflow_and_main_is_found(self):
        forms = {
            "import verrun.workflow": ["verrun.workflow"],
            "import verrun.main as app": ["verrun.main"],
            "import os, verrun.workflow.inner": ["verrun.workflow.inner"],
            "from verrun import workflow": ["verrun.workflow"],
            "from verrun import core, main as app": ["verrun.main"],
            "from verrun.workflow import redact_history as redact": ["verrun.workflow", "verrun.workflow.redact_history"],
            "from . import workflow": ["verrun.workflow"],
            "from . import discovery, main as app": ["verrun.main"],
            "from .workflow import saved_log": ["verrun.workflow", "verrun.workflow.saved_log"],
            "from .main import run as start": ["verrun.main", "verrun.main.run"],
            "def late():\n    from . import workflow as engine\n    return engine": ["verrun.workflow"],
            "class Late:\n    def run(self):\n        import verrun.main as app\n        return app": ["verrun.main"],
            "try:\n    from .workflow import require\nexcept ImportError:\n    require = None":
                ["verrun.workflow", "verrun.workflow.require"],
        }
        for source, expected in forms.items():
            with self.subTest(source=source):
                self.assertEqual(forbidden(source), expected)

    def test_other_imports_are_allowed(self):
        allowed = (
            "import re, shutil",
            "import workflow",
            "import verrun.workflows",
            "from . import discovery, source_links",
            "from .core import atomic_write, require",
            "from .writer_locations import bounded as main",
            "from .. import workflow",
            "from other import main, workflow",
            "workflow = main = None",
        )
        for source in allowed:
            with self.subTest(source=source):
                self.assertEqual(forbidden(source), [])

    def test_extracted_modules_import_neither_workflow_nor_main(self):
        for name in EXTRACTED:
            with self.subTest(module=name):
                self.assertEqual(forbidden((SOURCE / name).read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main()
