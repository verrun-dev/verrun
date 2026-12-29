"""Configuration contracts for projects whose modules can share a parent."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, quality_checks
from verrun.kernel import config_primitives as modules


def row(path, *depends):
    return dict(path=path, depends_on=list(depends), unit_sources=["src/test"],
                integration_sources=[], unit_reports=[path + "/target/tests/*.xml"], integration_reports=[])


def options():
    layout = [row("lib"), row("lib/domain"), row("app/web", "lib/domain"), row("app/api", "app/web")]
    reports = {"test-" + str(i): item["unit_reports"][0] for i, item in enumerate(layout)}
    return dict(build_directories=["target"], module_layout=layout,
                checks=[dict(name="ALL", argv=["build"], reports=reports)],
                red=dict(argv=["run", "{module}", "{suite}"], reports="{module}/target/tests/*.xml"))


class ModuleLayout(unittest.TestCase):
    def test_invalid_path_edge_or_report_binding(self):
        for override in (dict(path="../foo"), dict(path="."), dict(path="a/-bad"), dict(path="a/../b"),
                         dict(path="a/.git"), dict(path="a/b,c"), dict(path="lib/domain"), dict(path=[]),
                         dict(depends_on=["other"]), dict(depends_on=["lib"]), dict(unit_sources="../other"),
                         dict(unit_sources=["../other"]), dict(unit_sources=["domain/src/test"]),
                         dict(integration_sources=["src/test/sub"]), dict(unit_reports=["lib/target/no.xml"]),
                         dict(unit_reports=["lib/domain/target/tests/*.xml"]), dict(extra=True)):
            with self.subTest(override=override), self.assertRaises(Blocked):
                q = options()
                q["module_layout"][0].update(override)
                quality_checks(q)

    def test_cycles_and_inconsistent_tables_are_refused(self):
        for value in ([], None, [{}], ["lib"]):
            with self.subTest(value=value), self.assertRaises(Blocked):
                quality_checks({**options(), "module_layout": value})
        q = options()
        q["module_layout"][1]["depends_on"] = ["app/api"]
        with self.assertRaisesRegex(Blocked, "cycle") as failure:
            quality_checks(q)
        self.assertEqual(failure.exception.code, "configuration_required")
        with self.assertRaises(Blocked):
            quality_checks({**options(), "modules": ["app"]})

    def test_longest_directory_and_consumers(self):
        q = options()
        quality_checks(q)
        self.assertEqual(q["modules"], ["lib", "lib/domain", "app/web", "app/api"])
        self.assertEqual(modules.module_for(q, "lib/domain/src/test/X.kt"), "lib/domain")
        self.assertEqual(modules.module_for(q, "lib/domains/X.kt"), "lib")
        self.assertEqual(modules.module_for(q, "app/webx/T.kt"), "")
        self.assertEqual(modules.module_consumers(q, {"lib/domain"}), {"lib/domain", "app/web", "app/api"})

    def test_legacy_unchanged(self):
        q = options()
        del q["module_layout"]
        q["modules"] = ["lib", "app"]
        quality_checks(q)
        self.assertEqual(modules.module_for(q, "lib/domain/T.kt"), "lib")
        self.assertEqual(modules.module_for({}, "lib/domain/T.kt"), "lib")
        self.assertEqual(modules.module_for(q, "libx/T.kt"), "")

    def test_review_can_extend_legacy_list_without_guessing_new_dependencies(self):
        q = options()
        q["modules"] = [row["path"] for row in q["module_layout"]] + ["warehouse"]
        quality_checks(q)
        self.assertEqual(modules.module_for(q, "warehouse/src/test/X.kt"), "warehouse")
        self.assertEqual(modules.module_consumers(q, {"app/api"}), set(q["modules"]))
        for extra in ("-unsafe", "new/child", ".", "lib/domain", "target", "bad,syntax"):
            with self.subTest(extra=extra), self.assertRaises(Blocked):
                quality_checks({**q, "modules": [*q["modules"], extra]})
