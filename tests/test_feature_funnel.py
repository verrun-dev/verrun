"""Feature triage must never invoke a live provider or spend a call to size a small task."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.features import funnel


class TriageTest(unittest.TestCase):
    def test_short_requests_and_single_module_changes_stay_on_the_existing_path(self):
        for request in ("Log HTTP results", "Add 3 files", "Update 15 files", "New Kotlin method on module x",
                        "Flytt autorisasjonen til httpkt-core, behold POM-filene", "Update 60 lines in src/one.py",
                        "Review " + "src/one.py " * 25):
            with self.subTest(request=request):
                self.assertFalse(funnel.needs_plan(request))

    def test_explicit_module_work_and_large_file_sets_need_a_plan(self):
        for request in ("Add 16 files", "Build a 60-file feature", "Refaktorering på tvers av de seks Maven-modulene",
                        "Support multiple JVM modules", "Create a new Maven module", "Lag ny modul",
                        "Refactor across the modules", "A multi-module change",
                        "\n".join(f"- src/part{i}.kt" for i in range(16))):
            with self.subTest(request=request):
                self.assertTrue(funnel.needs_plan(request))
