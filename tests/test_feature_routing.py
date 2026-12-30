"""Deterministic feature routing across file counts, modules, milestones and languages."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.features import feature_routing, funnel
from verrun.features.feature_routing import needs_plan, ordered_milestones

EXTENSIONS = ("kt", "java", "py", "rs", "zig", "ts")


class FeatureRoutingTest(unittest.TestCase):
    def test_funnel_reexports_needs_plan(self):
        self.assertIs(funnel.needs_plan, feature_routing.needs_plan)

    def test_three_vs_sixty_files_give_identical_decisions_across_languages(self):
        for ext in EXTENSIONS:
            small_list = "\n".join(f"- src/pkg/part_{i}.{ext}" for i in range(3))
            boundary_list = "\n".join(f"- src/pkg/part_{i}.{ext}" for i in range(15))
            threshold_list = "\n".join(f"- src/pkg/part_{i}.{ext}" for i in range(16))
            large_list = "\n".join(f"- `src/pkg/part_{i}.{ext}`" for i in range(60))
            repeated_small = " ".join(f"src/pkg/part_{i % 3}.{ext}" for i in range(60))
            with self.subTest(ext=ext):
                self.assertFalse(needs_plan(f"Update 3 files including src/app/main.{ext}"))
                self.assertFalse(needs_plan(f"Oppdater 3 filer i src/app/main.{ext}"))
                self.assertFalse(needs_plan(small_list))
                self.assertFalse(needs_plan(boundary_list))
                self.assertFalse(needs_plan(f"Review {repeated_small}"))
                self.assertTrue(needs_plan(f"Refactor 60 files around src/app/main.{ext}"))
                self.assertTrue(needs_plan(f"Endre 60 filer rundt src/app/main.{ext}"))
                self.assertTrue(needs_plan("Build a 60-file feature"))
                self.assertTrue(needs_plan("En 60-filers endring"))
                self.assertTrue(needs_plan(threshold_list))
                self.assertTrue(needs_plan(large_list))

    def test_module_creation_and_multi_module_requests_need_a_plan(self):
        for request in (
            "Create one new Maven module",
            "Create a new Maven module",
            "Add 1 new Gradle module",
            "Create one JVM module",
            "Opprett én ny Maven-modul",
            "Lag en ny modul",
            "Refaktorering på tvers av de seks Maven-modulene",
            "A multi-module change",
        ):
            with self.subTest(request=request):
                self.assertTrue(needs_plan(request))
        for request in (
            "New Kotlin method on module x",
            "Flytt autorisasjonen til httpkt-core, behold POM-filene",
            "Update 60 lines in src/one.py",
        ):
            with self.subTest(request=request):
                self.assertFalse(needs_plan(request))

    def test_ordered_milestones_with_backward_dependencies_in_english_and_norwegian(self):
        cases = (
            "## Milepæl 1: Parser\nLag parser.\n\n## Milepæl 2: CLI\nBygger på milepæl 1.",
            "## Milepæl 1: parser\n## Milepæl 2: CLI, bygger på 1",
            "## Milestone 1: Core parser\n## Milestone 2: CLI (depends on Milestone 1)",
            "Milestone 1: add parser. Milestone 2: after milestone 1, wire the CLI.",
            "Milepæl 1 lager parseren. Milepæl 2 bygger på milepæl 1 og knytter inn CLI.",
            "1. Fase 1 modell\n2. Fase 2 API (avhenger av fase 1)",
            "- **Phase 1**: Storage\n- **Phase 2** (builds on Phase 1): Replication",
            "## Stage 1: Schema\n## Stage 2: Adapter\n## Stage 3: Service\nDepends on: stages 1 and 2.",
            "## Steg 1: Modell\n## Steg 2: Kjøring\nKrever at steg 1 er ferdig.",
            "Trinn 1: les oppsett. Trinn 2: bruk modellen fra trinn 1 i kommandolinjen.",
            "## Milestone 1: Core\nBuild core.\n\n## Milestone 2: CLI\nBuild CLI.\n\nMilestone 2 depends on Milestone 1.",
            "## Milestone 1: Core\n## Milestone 2: CLI\nOrder: Milestone 1 -> Milestone 2",
        )
        for request in cases:
            with self.subTest(request=request):
                self.assertTrue(ordered_milestones(request))
                self.assertTrue(needs_plan(request))
        for ext in EXTENSIONS:
            milestone_with_three_files = (
                f"## Milestone 1: Core\nTouch src/a.{ext} and src/b.{ext}.\n"
                f"## Milestone 2: CLI (after Milestone 1)\nTouch src/c.{ext}."
            )
            single_with_three_files = f"Update src/a.{ext}, src/b.{ext} and tests/test_a.{ext}."
            with self.subTest(ext=ext):
                self.assertTrue(needs_plan(milestone_with_three_files))
                self.assertFalse(needs_plan(single_with_three_files))

    def test_ignores_code_blocks_ordinary_lists_and_false_dependencies(self):
        negatives = (
            "- Fix parser\n- Update CLI\n- Add regression test",
            "1. Parse header\n2. Parse body\n3. Format output",
            "1. Parse header\n2. Retry after 1 second",
            "## Milestone 1: Core parser\n## Milestone 2: Independent CLI",
            "## Milestone 1: Core (depends on Milestone 2)\n## Milestone 2: CLI",
            "## Milestone 1: Core\n## Milestone 2: CLI (depends on Milestone 2)",
            "## Milestone 1: Core (depends on Milestone 2)\n## Milestone 2: CLI (depends on Milestone 1)",
            "## Milestone 1: Core\n## Milestone 2: CLI (depends on Milestone 3)",
            "## Milestone 2: CLI (depends on Milestone 1)\n## Milestone 1: Core",
            "## Milestone 1: Core\n## Milestone 1: CLI (depends on Milestone 1)",
            "## Milestone 1: Core\n## Milestone 3: CLI (depends on Milestone 1)",
            "## Milestone 1: Core\nImplement only this. Milestone 2 is deferred and will build on Milestone 1.",
            "## Milestone 1: Core\n## Milestone 2: CLI — does not depend on Milestone 1",
            "## Milestone 1: Core\n## Milestone 2: CLI — doesn't build on Milestone 1",
            "## Milestone 1: Core\n## Milestone 2: CLI, independent of Milestone 1",
            "## Milestone 1: Core\n## Milestone 2: CLI without Milestone 1",
            "## Milepæl 1: Kjerne\n## Milepæl 2: CLI, avhenger ikke av milepæl 1",
            "## Milepæl 1: Kjerne\n## Milepæl 2: CLI skal ikke bygge på milepæl 1",
            "## Milepæl 1: Kjerne\n## Milepæl 2: CLI, uavhengig av milepæl 1",
            "## Milepæl 1: Kjerne\n## Milepæl 2: CLI uten milepæl 1",
            "## Milestone 1: Core\n## Milestone 2: Retry after 1 second and requires 1 flag",
            "## Milepæl 1: Kjerne\n## Milepæl 2: Nytt forsøk etter 1 sekund, krever 1 nøkkel",
            "## Milestone 1: Core\n## Milestone 2: Depends on 1 environment variable and 1.2 protocol",
            "Fix formatting:\n```markdown\n## Milestone 1: A\n## Milestone 2: after Milestone 1\nCreate one new Maven module\nRefactor 60 files\n```\n",
            "Fix log parser:\n~~~\n" + "\n".join(f"src/p{i}.py" for i in range(25)) + "\n~~~\n",
            "Example:\n\n    ## Milestone 1: A\n    ## Milestone 2: depends on Milestone 1\n",
            "Clarify docstring mentioning `Milestone 1: A` and `Milestone 2: depends on Milestone 1`.",
        )
        for request in negatives:
            with self.subTest(request=request):
                self.assertFalse(ordered_milestones(request))
                self.assertFalse(needs_plan(request))


if __name__ == "__main__":
    unittest.main()
