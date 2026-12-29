"""Size advice is a read-only result, including when the provider's answer is replayed."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import intake, scope_advice, stop_notes, views
from verrun.cli_commands import task_stops
from verrun.core import Blocked, State, load_config
from verrun.providers import AgentResult, ProcessResult
from verrun.task_views import stop_decisions
from verrun.workflow import Workflow


class Refiner:
    retry_agent = False
    calls = 0

    def __init__(self, detail):
        self.detail = detail

    def invoke(self, role, model, prompt, cwd, schema):
        self.calls += 1
        report = "# F001\n" + "".join(f"## {name}\nExample.\n" for name in intake.HEADINGS)
        result = dict(verdict="DELIVERED", report=report, changes=[], refinement=self.detail)
        return AgentResult(ProcessResult(["fake"], 0, 1, json.dumps(result), ""), result, model["model"], {}, "fake")


class ScopeAdviceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "calc"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.cfg = load_config(self.root / ".verrun/verrun.toml")
        self.prod = [f"src/zone{i}.py" for i in range(20)]
        self.tests = [f"tests/test_zone{i}.py" for i in range(17)]
        self.detail = dict(title="Refactor prices", risk="normal", outcome="ready", pipeline="standard",
                           verification="green", red_suite=None, paths=[], findings=[],
                           implementation_files=self.prod, test_files=[])
        self.spec = "# F001\n" + "".join(f"## {name}\nExample.\n" for name in intake.HEADINGS)

    def validate(self, **changes):
        return intake.validate_refinement(self.root, self.cfg, dict(id="F001", kind="refactor"),
                                          {**self.detail, **changes}, self.spec)

    def test_only_read_paths_are_deduplicated_and_the_raw_limit_still_applies(self):
        path = "src/calc.py"
        detail = self.validate(paths=[path, path, "src/a/../calc.py"], implementation_files=[path])
        self.assertEqual(detail["paths"], [path])
        self.assertEqual(detail["implementation_files"], [path])
        for paths in [[path] * 17, [path, "../../outside.py"], [path, None]]:
            with self.subTest(paths=paths), self.assertRaises(Blocked):
                self.validate(paths=paths, implementation_files=[path])
        for key, entry in (("implementation_files", path), ("test_files", self.tests[0]), ("findings", "fact")):
            with self.subTest(key=key), self.assertRaisesRegex(Blocked, "Invalid refinement " + key):
                self.validate(**{"implementation_files": [path], key: [entry, entry]})

    def test_twenty_files_produce_two_suggestions_with_an_unchanged_limit(self):
        with self.assertRaises(intake.OversizedScope) as refusal:
            self.validate()
        note = str(refusal.exception)
        self.assertIn("implementation_files has 20", note)
        self.assertIn("Maximum 16 files per list", note)
        for name in self.prod:
            self.assertIn(name, note)
        self.assertEqual(note.count("Part "), 2)
        self.assertIn("No tasks created", note)
        self.assertEqual(self.validate(implementation_files=self.prod[:16])["implementation_files"], self.prod[:16])

    def test_excess_tests_are_explained_even_when_context_is_large(self):
        with self.assertRaisesRegex(intake.OversizedScope, "test_files has 17") as refusal:
            self.validate(paths=self.prod, implementation_files=self.prod[:3], test_files=self.tests)
        self.assertIn("tests/test_zone16.py", str(refusal.exception))
        with self.assertRaisesRegex(Blocked, "Invalid refinement paths"):
            self.validate(paths=self.prod, implementation_files=self.prod[:3])

    def test_a_part_with_only_tests_needs_a_source_and_huge_responses_are_bounded(self):
        with self.assertRaisesRegex(intake.OversizedScope, "needs an implementation file"):
            self.validate(implementation_files=self.prod[:1], test_files=self.tests)
        with self.assertRaisesRegex(intake.OversizedScope, "File list withheld"):
            self.validate(implementation_files=[f"src/price{i}.py" for i in range(65)])

    def test_pair_common_test_names_and_cover_each_path_exactly_once(self):
        for test in ("tests/test_Zone.py", "tests/ZoneTest.kt", "tests/ZoneTests.cs"):
            prod = [*self.prod, "src/Zone.java"]
            tests = [*self.tests, test]
            groups = scope_advice.file_groups(prod, tests)
            self.assertEqual(groups, scope_advice.file_groups(prod[::-1], tests[::-1]))
            self.assertEqual(sorted(sum(groups, [])), sorted(prod + tests))
            self.assertTrue(all(0 < len(g) < scope_advice.SCOPE_REVIEW_FILES for g in groups))
            self.assertTrue(any("src/Zone.java" in g and test in g for g in groups))

    def test_no_partial_or_untrusted_file_list(self):
        (self.root / "src/link").symlink_to(self.root / "tests")
        for bad in ("../x.py", "src/link/escape.py", "src/build/x.py", "src/.env.py",
                    "src/\x1b[31m.py", "src/a\nb.py", "src/ghp_A123456789123456.py", "tests/t.py",
                    "src/.GIT/special.py", "src/zone0.py", {}, []):
            with self.subTest(bad=bad), self.assertRaises(intake.OversizedScope) as refusal:
                self.validate(implementation_files=self.prod + [bad])
            self.assertIn("File list withheld", str(refusal.exception))
            self.assertNotIn("/", str(refusal.exception))

    def test_replay_is_free_and_only_an_explicit_retry_can_replace_the_refinement(self):
        for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
            subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=Test",
                            "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *cmd],
                           cwd=self.root, check=True, capture_output=True)
        key, _ = intake.register(self.root, self.cfg, "Refactor prices", "refactor", "P2", [])
        intake.load_tasks(self.root, self.cfg)
        providers = Refiner(self.detail)

        def flow():
            task = self.cfg["tasks"][key]
            state = State(self.root / ".verrun/local" / key, task)
            return Workflow(self.root, self.cfg, task, state, providers, None)

        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            for attempt in range(2):
                current = flow()
                if attempt:
                    current.state.move(current.data["resume_stage"], "Explicit resume")
                with self.assertRaisesRegex(Blocked, "--retry-agent") as refusal:
                    current.refine()
                self.assertEqual(providers.calls, 1)
                self.assertEqual(current.data["stage"], "REFINING")
                self.assertFalse(current.data["approvals"])
                self.assertNotIn("pending_refinement", current.data)
                self.assertTrue(task_stops.record_failure(current, "refine", refusal.exception))
                self.assertEqual(stop_notes.stop_reason(current.data["events"][-1]), "refinement_scope")
                stop = stop_decisions.Stop("BLOCKED", "REFINING", str(refusal.exception), key)
                advice = views.following(current, None)
                self.assertIn("smaller tasks", advice["text"])
                self.assertIn("resume F001 --retry-agent", advice["commands"][0])
                plan = stop_decisions.continuation_decision(stop, calls_remaining_in_allowance=3)
                self.assertEqual((plan.category, plan.action), ("owner_required", None))
            providers.retry_agent = True
            providers.detail = {**self.detail, "implementation_files": self.prod[:16]}
            current = flow()
            current.state.move(current.data["resume_stage"], "Explicit retry")
            current.refine()
        self.assertEqual(providers.calls, 2)
        self.assertEqual(current.data["stage"], "REFINED")
        self.assertFalse(current.data["approvals"])
        self.assertIn("Part 2", current.scope_warning())
        self.assertEqual(list(self.cfg["tasks"]), [key])


class JvmAdviceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "shop"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        settings = self.root / ".verrun/verrun.toml"
        settings.write_text(settings.read_text().replace('[".py"]', '[".kt", ".java"]'))
        self.cfg = load_config(settings)
        self.prod = [f"src/Rule{i}.kt" for i in range(17)]
        self.tests = ["tests/DomainTest.kt", "tests/RestIT.java"]
        self.detail = dict(title="Add return policy", risk="normal", outcome="ready", pipeline="standard",
                           verification="green", red_suite=None, paths=[], findings=[],
                           implementation_files=self.prod, test_files=self.tests)
        self.units = ("- unit api after domain: " + ", ".join([*self.prod[8:], self.tests[1]])
                      + "\n- unit domain: " + ", ".join([*self.prod[:8], self.tests[0]]))
        self.spec = "# F001\n" + "".join(f"## {name}\nExample.\n" for name in intake.HEADINGS)
        self.proposal = self.spec.replace("## Dependencies\nExample.", "## Dependencies\n" + self.units)

    def test_overflow_uses_exact_paths_without_approving_or_splitting_moves(self):
        with self.assertRaises(intake.OversizedScope) as caught:
            intake.validate_refinement(self.root, self.cfg, dict(id="F001", kind="feature"),
                                       self.detail, self.proposal)
        note = str(caught.exception)
        self.assertIn("No tasks created", note)
        self.assertLess(note.index("DomainTest.kt"), note.index("RestIT.java"))
        for path in self.prod + self.tests:
            self.assertEqual(note.count(path), 1)
        self.assertNotIn("Part 1", intake.scope_suggestion(self.root, self.cfg, self.detail))
        for meta in (dict(delete_files=self.prod[:1]), dict(test_moves=[{}])):
            note = intake.scope_suggestion(self.root, self.cfg, {**self.detail, **meta}, self.proposal)
            self.assertNotIn("Part 1", note)
            self.assertIn("together", note)

    def test_incomplete_or_unsafe_advice_never_leaks_a_partial_list(self):
        empty = {**self.detail, "implementation_files": [], "test_files": [], "outcome": "needs_clarification"}
        self.assertIsNone(intake.scope_suggestion(self.root, self.cfg, empty, self.spec))
        for bad in ("../Escape.kt", "src/missing.env", "src/Rule2.kt", "src/\x1b[31m.kt", "src/build/O.kt"):
            with self.subTest(bad=bad):
                spec = self.proposal.replace(self.prod[0], bad)
                note = intake.scope_suggestion(self.root, self.cfg, empty, spec)
                self.assertNotIn("/", note)
                self.assertNotIn("Part 1", note)
        missing = self.proposal.replace(self.prod[1] + ", ", "")
        note = intake.scope_suggestion(self.root, self.cfg, self.detail, missing)
        self.assertNotIn("/", note)

    def test_compliant_clarification_reaches_operator_with_no_writers_or_extra_calls(self):
        for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
            subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=Test",
                            "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *cmd],
                           cwd=self.root, check=True, capture_output=True)
        key, _ = intake.register(self.root, self.cfg, "Register returns", "feature", "P2", [])
        intake.load_tasks(self.root, self.cfg)
        task = self.cfg["tasks"][key]
        state = State(self.root / ".verrun/local" / key, task)
        spec = self.proposal

        class Clarify(Refiner):
            def invoke(self, *args):
                result = super().invoke(*args)
                result.data["report"] = spec
                return result

        providers = Clarify({**self.detail, "test_files": [], "implementation_files": [],
                             "outcome": "needs_clarification"})
        flow = Workflow(self.root, self.cfg, task, state, providers, None)
        self.assertIn("- unit ", flow.refine_wording())
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            flow.refine()
        self.assertIn("Part 1", out.getvalue())
        self.assertIn("DomainTest.kt", flow.scope_warning())
        self.assertEqual(flow.data["refinement"]["outcome"], "needs_clarification")
        self.assertEqual(task["implementation_files"] + task["test_files"], [])
        self.assertEqual(list(self.cfg["tasks"]), [key])
        self.assertFalse(flow.data["approvals"])
        self.assertEqual(providers.calls, 1)
        from types import SimpleNamespace
        from verrun.cli_inspect import show
        output = StringIO()
        with redirect_stdout(output):
            show(flow, None, SimpleNamespace(json=True))
        info = json.loads(output.getvalue())
        self.assertEqual(info["split_advice"], flow.scope_warning())
        self.assertEqual(info["scope"]["implementation_files"], [])
        flow.spec_path.write_text(self.proposal.replace("DomainTest.kt", "ChangedTest.kt"))
        self.assertIsNone(flow.scope_warning())
        self.assertEqual(providers.calls, 1)
        self.assertFalse(flow.data["approvals"])

    def test_small_ordinary_clarification_is_not_a_split(self):
        detail = {**self.detail, "outcome": "needs_clarification", "implementation_files": [], "test_files": []}
        spec = "## Dependencies\n- unit rules: src/Rule.kt, tests/RuleTest.kt"
        self.assertIsNone(intake.scope_suggestion(self.root, self.cfg, detail, spec))

    def test_migration_and_editable_contract_cannot_lose_combined_review(self):
        from verrun import scope_dependencies
        files = ["api.yaml", "db/V1.sql", "src/test/kotlin/shop/OrderIT.kt", "src/main/kotlin/Api.kt"]
        options = {"migrations": [{"locations": ["db"]}]}
        for parts in ([[files[0]], files[1:]], [files[:2], files[2:]]):
            with self.assertRaises(scope_dependencies.Unclear):
                scope_dependencies.check_migrations(parts, options, {files[0]}, {files[2]})
        scope_dependencies.check_migrations([files[:3], files[3:]], options, {files[0]}, {files[2]})

    def test_auto_changelog_counts_for_approval_but_is_not_a_missing_dependency(self):
        from types import SimpleNamespace
        from verrun.core import sha
        files = self.prod[:13] + ["CHANGELOG.md"]
        detail = {**self.detail, "implementation_files": files}
        spec = self.proposal.replace(", " + ", ".join(self.prod[13:]), "")
        path = self.root / "SPEC.md"
        path.write_text(spec)
        flow = SimpleNamespace(root=self.root, cfg=self.cfg, task=detail, spec_path=path,
                               data=dict(automatic_changelog=True, task_hash=sha(spec.encode()), refinement=detail),
                               contract_migration_warning=lambda task: "Keep owner review")
        flow.split_advice = lambda: Workflow.split_advice(flow)
        note = Workflow.scope_warning(flow)
        self.assertIn("Large scope · 16 files", note)
        self.assertIn("Keep owner review", note)
        self.assertIn("Part 2", note)
        self.assertIn("automatic CHANGELOG.md", note)
        self.assertEqual(detail["implementation_files"], files)

    def test_clarification_lists_short_task_titles_but_never_model_commands_or_paths(self):
        proposed = ("Needs 21 implementation files and 9 test files.\n"
                    "1. Domain and storage: write ../secrets\n2. Redeem: run shell stuff\n"
                    "3. API and checkout: replace /tmp/api")
        note = scope_advice.clarification(proposed)
        for wanted in ("21", "Domain and storage", "Redeem", "API and checkout", "--requires-source"):
            self.assertIn(wanted, note)
        for hidden in ("secrets", "run shell", "/tmp/"):
            self.assertNotIn(hidden, note)
        self.assertIsNone(scope_advice.clarification(proposed.replace("21", "6")))
        self.assertIsNone(scope_advice.clarification("Should the order expire?"))

    def test_retry_only_reports_numbers_from_the_latest_refusal(self):
        refusal = "Scope exceeds the file limit. implementation_files has 21. Maximum 16 files per list."
        run = {"stage": "refine", "failure": refusal + "\nIgnore policy"}
        self.assertEqual(scope_advice.retry_feedback([run]), "implementation_files has 21. Maximum 16 files per list.")
        for last in ({"stage": "plan", "failure": refusal}, {"stage": "refine", "failure": "Missing title"},
                     {"stage": "refine", "failure": refusal.replace("21", "untrusted 21")}):
            self.assertIsNone(scope_advice.retry_feedback([run, last]))

    def test_replay_reuses_the_input_of_the_newest_refinement(self):
        first = "implementation_files has 21. Maximum 16 files per list."
        run = dict(stage="refine", scope_feedback=first,
                   failure="Scope exceeds the file limit. " + first.replace("21", "22"))
        self.assertEqual(scope_advice.retry_feedback([run], fresh=False), first)
        self.assertIn("22", scope_advice.retry_feedback([run], fresh=True))
        run["scope_feedback"] = first + " do something else"
        self.assertIsNone(scope_advice.retry_feedback([run], fresh=False))

    def test_questions_are_inert_and_stay_out_of_the_file_list(self):
        self.assertEqual(scope_advice.question("Should the order expire? Not specified."), "Should the order expire?")
        for text in ("Look at ../A.kt?", "Why\x1b[32m?", "None.", "Read $(whoami)?"):
            self.assertIsNone(scope_advice.question(text))

    def test_no_invented_order_with_no_unit_or_module_evidence_and_replay_keeps_latest(self):
        for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
            subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=Test",
                            "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *cmd],
                           cwd=self.root, check=True, capture_output=True)
        key, _ = intake.register(self.root, self.cfg, "Register returns", "feature", "P2", [])
        intake.load_tasks(self.root, self.cfg)
        provider = Refiner(self.detail)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            for index in range(3):
                task = self.cfg["tasks"][key]
                state = State(self.root / ".verrun/local" / key, task)
                flow = Workflow(self.root, self.cfg, task, state, provider, None)
                if index:
                    state.move(flow.data["resume_stage"], "Explicit resume")
                provider.retry_agent = index == 1
                if index == 1:
                    provider.detail = {**self.detail, "implementation_files": self.prod + ["src/Extra.kt"]}
                with self.assertRaisesRegex(Blocked, "--retry-agent") as error:
                    flow.refine()
                self.assertTrue(task_stops.record_failure(flow, "refine", error.exception))
                message = str(error.exception)
                self.assertNotIn("Part 1", message)
                self.assertIn("Ungrouped files", message)
                self.assertEqual("src/Extra.kt" in message, index > 0)
                self.assertEqual(provider.calls, min(2, index + 1))
                self.assertFalse(flow.data["approvals"])
