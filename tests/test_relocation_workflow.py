"""One approved preserve transfer, through two report groups and an actual local Git commit."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_verrun as legacy
from verrun import candidate_views, commit
from verrun.core import Blocked, State, load_config
from verrun.intake import register, load_tasks
from verrun.quality import Quality
from verrun.workflow import Workflow

CONFIG = """schema_version = 2
project = "transfer"
[quality]
diff = ["git", "diff", "--check"]
modules = ["domain", "web"]
build_directories = ["build"]
[quality.red]
argv = ["gradle", ":{module}:test", "--tests", "{suite}"]
reports = "{module}/build/TEST-*.xml"
java = 21
failure_types = ["java.lang.AssertionError"]
suite = "fully qualified test class"
assertion = "a JUnit assertion"
example = 'assertEquals(0, count, "{marker} reason")'
[[quality.checks]]
name = "ALL"
argv = ["gradle", "clean", "build"]
java = 21
reports.domain = "domain/build/TEST-*.xml"
reports.web = "web/build/TEST-*.xml"
[workspace]
files = [".gitignore"]
prefixes = ["domain/", "web/"]
[classification]
source_extensions = [".java", ".kt"]
production_directories = ["*/src/main"]
test_directories = ["*/src/test"]
documentation_extensions = [".md"]
documentation_files = ["README.md"]
documentation_directories = []
"""
OLD = "domain/src/main/java/shop/Rate.java"
TEST = "domain/src/test/java/shop/RateTest.java"
NEW = OLD.replace("domain/", "web/")
TARGET = TEST.replace("domain/", "web/")
EXTRA = "domain/src/test/java/shop/AnotherTest.java"
HELPER = TEST.replace("RateTest", "Checks")
COPY = TARGET.replace("RateTest", "Checks")
CHECKS = "package shop;\nfinal class Checks {\n    static void same(int a, int b) { assertEquals(a, b); }\n}\n"
ORIGINAL = "package shop;\nclass Rate { int net() { return 42; } }\n"
BODY = "package shop;\nclass RateTest {\n    @Test void net() { assertEquals(42, new Rate().net()); }\n}\n"


def location(module, check="ALL"):
    return dict(group=f"{check}-{module}", module=module, owner="shop.RateTest", method="net")


class Transfer(legacy.FakeProviders):
    def __init__(self, sources, tests, moves):
        super().__init__()
        self.detail = dict(test_files=list(tests), implementation_files=list(sources),
                           delete_files=[TEST, OLD], test_moves=moves, verification="preserve",
                           paths=[OLD, TEST], title="Move rates", red_suite=None, findings=[], test_updates=[])
        self.changes = {"tests": tests, "implement": sources}

    def edits(self, stage, cwd):
        """What the writer sends. It leaves a file that is right already."""
        before = {path: (cwd / path).read_text() if (cwd / path).exists() else "" for path in self.changes[stage]}
        return [{"path": path, "before": before[path], "after": text}
                for path, text in self.changes[stage].items() if text != before[path]]

    def invoke(self, role, model, prompt, cwd, schema):
        stage = re.match(r"Task (\S+) · (\S+) · ", prompt)[2]
        if stage in self.changes:
            data = legacy.sample_result(dict(task_id="F001", stage=stage), "DELIVERED", self.edits(stage, cwd))
            return legacy.AgentResult(legacy.ProcessResult(["fake"], 0, 0.01, "", ""), data, model["model"], {}, "fake")
        result = super().invoke(role, model, prompt, cwd, schema)
        if stage == "plan":
            result.data["plan_files"] = [
                dict(path=edit["path"], change="create" if edit["after"] and not edit["before"]
                     else "change_tests" if kind == "tests" else "modify")
                for kind in self.changes for edit in self.edits(kind, cwd)]
        if stage == "refine":
            result.data["refinement"].update(self.detail)
        return result


def transfer(root, sources, tests, moves, config=None):
    cfg = config or load_config(root / ".verrun/verrun.toml", include_local=False)
    local = root / cfg["verrun"]["local_directory"]
    key, _ = register(root, cfg, "Move rates without changing behavior", "refactor", "P1", [])
    load_tasks(root, cfg)
    task = cfg["tasks"][key]
    flow = Workflow(root, cfg, task, State(local / key, task), Transfer(sources, tests, moves),
                    Quality(cfg, cache=local / "cache/consumers"))
    flow.refine()
    return flow


class TransferTest(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root).decode().strip()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for path, content in [(TEST, BODY), (OLD, ORIGINAL), (".verrun/verrun.toml", CONFIG),
                              (".gitignore", ".verrun/local/\n"), ("web/marker", "web\n")]:
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "test@example.invalid")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.start = self.git("rev-parse", "HEAD")
        self.missing = False
        self.builds = []
        self.tests = {TEST: "", TARGET: BODY}
        self.enterContext(patch.object(Quality, "runtime_identity", return_value=[{"gradle": ["fake", 1]}, {}]))
        self.enterContext(patch.object(Quality, "process", autospec=True, side_effect=self.process))

    def process(self, quality, argv, cwd, evidence, name, *args, **kwargs):
        if argv[0] == "git":
            process = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
            return legacy.answered(process.stdout, process.stderr, process.returncode), {"gate": name}
        self.assertEqual(argv[0], "gradle")
        moved = (cwd / NEW).exists()
        self.assertEqual((cwd / TARGET).exists(), moved)
        self.assertEqual((cwd / TEST).exists(), not moved)
        self.assertEqual((cwd / OLD).exists(), not moved)
        self.assertEqual((cwd / COPY).exists(), (self.root / COPY).exists() or moved and COPY in self.tests)
        self.builds.append(name)
        for module in ("domain", "web"):
            cases = '<testcase classname="shop.Keep" name="other"/>'
            if module == ("web" if moved else "domain") and not (moved and self.missing in (True, name)):
                cases += '<testcase classname="shop.RateTest" name="net"/>'
            if module == "domain" and (cwd / EXTRA).exists():
                cases += '<testcase classname="shop.AnotherTest" name="net"/>'
            report = cwd / module / "build/TEST-rate.xml"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(f'<testsuite name="shop" tests="{cases.count("<testcase")}" failures="0" errors="0">'
                              f'{cases}</testsuite>')
        return legacy.answered(), dict(gate=name, exit_code=0)

    def second_check(self):
        """Run the same tests in one more check, as a project does for a second JDK. Gives one move for each."""
        first = CONFIG[CONFIG.index("[[quality.checks]]"):CONFIG.index("[workspace]")]
        (self.root / ".verrun/verrun.toml").write_text(
            CONFIG.replace("[workspace]", first.replace('"ALL"', '"NEXT"') + "[workspace]"))
        self.git("commit", "-qam", "second check")
        self.start = self.git("rev-parse", "HEAD")
        return [{"from": location("domain", check), "to": [location("web", check)]} for check in ("ALL", "NEXT")]

    def run_transfer(self, moves=None):
        self.flow = flow = transfer(self.root, {OLD: "", NEW: ORIGINAL}, self.tests,
                                    moves or [{"from": location("domain"), "to": [location("web")]}])
        with self.assertRaisesRegex(Blocked, "person"):
            flow.approve("baseline", lambda *_: True, actor="automatic")
        flow.approve("baseline", lambda *_: True)
        flow.advance()
        self.assertEqual(flow.data["stage"], "PLAN_APPROVAL_REQUIRED")
        flow.approve("plan", lambda *_: True)
        flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        flow.approve("final", lambda *_: True)
        return commit.create(self.root, commit.plan(flow))

    def test_transfer(self):
        made = self.run_transfer()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.start)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "verrun/F001"), made)
        self.assertEqual(self.git("show", f"{made}:{TARGET}"), BODY.strip())
        self.assertEqual(self.git("show", f"{made}:{NEW}"), ORIGINAL.strip())
        self.assertFalse(self.git("ls-tree", made, "--", TEST, OLD))
        self.assertEqual((self.root / TEST).read_text(), BODY)

    def test_transfer_that_two_checks_report(self):
        made = self.run_transfer(self.second_check())
        self.assertEqual(self.git("rev-parse", "verrun/F001"), made)
        self.assertEqual(self.git("show", f"{made}:{TARGET}"), BODY.strip())
        self.assertFalse(self.git("ls-tree", made, "--", TEST, OLD))
        latest = candidate_views.latest_gates(self.flow.data, self.flow.candidate_hash())
        self.assertTrue(latest["ALL"]["passed"] and latest["NEXT"]["passed"])

    def use_helper(self, copy):
        """The test checks through a helper in a file of its own. Both files have blanks that no new file can have."""
        self.tests.update({TARGET: BODY.replace("assertEquals", "Checks.same"), COPY: copy})
        for path, text in ((TEST, self.tests[TARGET]), (HELPER, CHECKS)):
            (self.root / path).write_text(text.replace("{\n", "{  \n", 1))
        self.git("add", ".")
        self.git("commit", "-qm", "helper")

    def test_an_unchanged_helper_follows_its_test_without_a_proof_of_its_own(self):
        self.use_helper(CHECKS)
        made = self.run_transfer()
        self.assertEqual(self.git("show", f"{made}:{COPY}"), CHECKS.strip())
        self.assertEqual(self.git("show", f"{made}:{TARGET}"), self.tests[TARGET].strip())
        self.assertFalse(self.flow.needs_characterisation())

    def test_a_helper_copy_is_not_built_on_the_original_code_with_a_new_test(self):
        self.use_helper(CHECKS)
        self.tests[EXTRA] = BODY.replace("RateTest", "AnotherTest")
        made = self.run_transfer(self.second_check())
        self.assertEqual(self.flow.characterisation_edits().keys(), {EXTRA})
        self.assertEqual(self.git("show", f"{made}:{COPY}"), CHECKS.strip())

    def test_an_approved_helper_that_is_there_already_needs_no_proof(self):
        self.use_helper(CHECKS)
        (self.root / COPY).parent.mkdir(parents=True)
        (self.root / COPY).write_text(CHECKS)
        self.git("add", ".")
        self.git("commit", "-qm", "same helper")
        self.start = self.git("rev-parse", "HEAD")
        made = self.run_transfer()
        self.assertEqual(self.git("show", f"{made}:{TARGET}"), self.tests[TARGET].strip())
        self.assertFalse(self.git("diff", "--name-only", self.start, made, "--", COPY))

    def test_a_changed_helper_stops_before_any_build(self):
        self.use_helper(CHECKS.replace("assertEquals(a, b);", ""))
        with self.assertRaisesRegex(Blocked, f"{COPY}: line 3 differs from {HELPER}.* Copy a helper file whole"):
            self.run_transfer()
        self.assertEqual(self.flow.data["stage"], "TEST_IMPLEMENTATION")
        self.assertEqual(self.builds, [])
        self.assertNotIn("verrun/F001", self.git("branch"))

    def refine_impossible(self, *answers, auto=False, **detail):
        """The refiner declares each given set of moves in turn. Returns the flow, the prompts and the stop."""
        cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        key, _ = register(self.root, cfg, "Move rates without changing behavior", "refactor", "P1", [])
        load_tasks(self.root, cfg)
        task, waiting = cfg["tasks"][key], list(answers)
        provider = Transfer({OLD: "", NEW: ORIGINAL}, self.tests, None)
        provider.detail.update(detail)
        ask, prompts = provider.invoke, []

        def invoke(role, model, prompt, cwd, schema):
            prompts.append(prompt)
            provider.detail["test_moves"] = waiting.pop(0)
            return ask(role, model, prompt, cwd, schema)

        provider.invoke = invoke
        flow = Workflow(self.root, cfg, task, State(self.root / ".verrun/local" / key, task), provider, Quality(cfg))
        flow.auto, flow.call_limit, stop = auto, 18 if auto else None, None
        try:
            flow.refine()
        except Blocked as error:
            stop = error
        self.assertEqual(self.builds, [])
        return flow, prompts, stop

    def test_a_move_that_nobody_can_deliver_stops_with_the_refinement(self):
        renamed = [{"from": location("domain"), "to": [dict(location("web"), method="amount")]}]
        flow, prompts, stop = self.refine_impossible(renamed)
        self.assertEqual(len(prompts), 1)
        self.assertRegex(str(stop), "shop.RateTest.net cannot become shop.RateTest.amount")
        self.assertEqual(stop.code, "refinement_scope")
        self.assertEqual(flow.data["stage"], "REFINING")

    def test_a_production_file_can_be_deleted_when_no_test_moves(self):
        flow, _, stop = self.refine_impossible([], test_files=[], delete_files=[OLD])
        self.assertIsNone(stop)
        self.assertEqual(flow.data["stage"], "REFINED")
        self.assertEqual(flow.data["refinement"]["delete_files"], [OLD])
        self.assertNotIn("test_moves", flow.data["refinement"])  # An empty list is not kept.

    def test_an_automatic_run_asks_the_refiner_once_more_for_a_move_that_can_be_delivered(self):
        renamed = [{"from": location("domain"), "to": [dict(location("web"), method="amount")]}]
        kept = [{"from": location("domain"), "to": [location("web")]}]
        flow, prompts, stop = self.refine_impossible(renamed, kept, auto=True)
        self.assertIsNone(stop)
        self.assertEqual(flow.data["stage"], "REFINED")
        self.assertEqual(flow.data["refinement"]["test_moves"], kept)
        self.assertNotIn("cannot become", prompts[0])
        self.assertIn("shop.RateTest.net cannot become shop.RateTest.amount", prompts[1])

    def test_an_automatic_run_asks_only_once_more(self):
        renamed = [{"from": location("domain"), "to": [dict(location("web"), method="amount")]}]
        _, prompts, stop = self.refine_impossible(renamed, renamed, renamed, auto=True)
        self.assertEqual(len(prompts), 2)
        self.assertRegex(str(stop), "shop.RateTest.net cannot become shop.RateTest.amount")

    def test_another_helper_in_the_new_module_stops_with_the_refinement(self):
        self.use_helper(CHECKS)
        (self.root / COPY).parent.mkdir(parents=True)
        (self.root / COPY).write_text(CHECKS.replace("assertEquals(a, b);", ""))
        self.git("add", ".")
        self.git("commit", "-qm", "another helper")
        _, prompts, stop = self.refine_impossible([{"from": location("domain"), "to": [location("web")]}])
        self.assertEqual(len(prompts), 1)
        self.assertRegex(str(stop), f"{COPY}: line 3 differs from {HELPER}.*already")

    def test_each_check_must_declare_its_own_move(self):
        with self.assertRaisesRegex(Blocked, "lost without a declared move at NEXT-domain"):
            self.run_transfer(self.second_check()[:1])
        self.assertNotIn("verrun/F001", self.git("branch"))

    def test_moved_test_missing_from_one_of_two_checks_fails_green(self):
        self.missing = "NEXT"
        with self.assertRaisesRegex(Blocked, "moved but not found with the approved count at NEXT-web"):
            self.run_transfer(self.second_check())
        self.assertNotIn("verrun/F001", self.git("branch"))

    def test_two_checks_cannot_hide_a_swapped_or_weakened_test(self):
        from verrun.policy.relocations import check_tests
        second, other = TEST.replace("RateTest", "PriceTest"), TARGET.replace("RateTest", "PriceTest")
        price = BODY.replace("RateTest", "PriceTest").replace("42", "99")
        (self.root / second).write_text(price)

        def move(check, source, target):
            return {"from": dict(location("domain", check), owner="shop." + source),
                    "to": [dict(location("web", check), owner="shop." + target)]}

        self.second_check()
        cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        straight = [move(check, name, name) for check in ("ALL", "NEXT") for name in ("RateTest", "PriceTest")]
        swapped = straight[:2] + [move("NEXT", "RateTest", "PriceTest"), move("NEXT", "PriceTest", "RateTest")]
        good = {TEST: "", second: "", TARGET: BODY, other: price}
        for name, moves, edits, refusal in (
                ("intact", straight, good, None),
                ("weakened", straight, {**good, other: price.replace("99", "0")}, "assertions"),
                ("swapped in one check", swapped, good, "assertions"),
                ("undeclared", straight, {**good, other: price.replace("@Test", "@Test void more() {}\n    @Test")},
                 "assertions|Undeclared")):
            detail = dict(test_moves=moves, test_files=list(good), verification="preserve",
                          delete_files=[TEST, second], implementation_files=[OLD])
            with self.subTest(name):
                if refusal:
                    with self.assertRaisesRegex(Blocked, refusal):
                        check_tests(self.root, cfg, detail, edits)
                else:
                    self.assertEqual(check_tests(self.root, cfg, detail, edits), set(good))

    def test_added_characterisation_runs_before_and_after(self):
        self.tests[EXTRA] = BODY.replace("RateTest", "AnotherTest")
        self.run_transfer()

    def test_characterisation_reuse_is_recorded_once_per_verified_replay(self):
        self.tests[EXTRA] = BODY.replace("RateTest", "AnotherTest")
        flow = transfer(self.root, {OLD: "", NEW: ORIGINAL}, self.tests,
                        [{"from": location("domain"), "to": [location("web")]}])
        flow.approve("baseline", lambda *_: True)
        flow.advance()
        flow.approve("plan", lambda *_: True)
        flow.advance(stop="IMPLEMENTATION")
        self.assertEqual(flow.data["stage"], "IMPLEMENTATION")
        self.assertFalse(flow.data.get("reused"))
        label = "check:characterisation"
        checks = len(flow.data["gates"])
        for count in (1, 2):
            records = flow.quality_run("green", characterisation=True)
            self.assertEqual(flow.data.get("reused"), [label] * count)
            self.assertEqual(len(flow.data["gates"]), checks)

        report = flow.state.directory / records[0]["evidence"] / "ALL-domain/TEST-rate.xml"
        report.write_text("changed")
        with self.assertRaisesRegex(Blocked, "evidence differs"):
            flow.quality_run("green", characterisation=True)
        self.assertEqual(flow.data["reused"], [label, label])

    def test_lost_target_fails_green(self):
        self.missing = True
        with self.assertRaisesRegex(Blocked, "moved but not found") as lost:
            self.run_transfer()
        self.assertNotIn("verrun/F001", self.git("branch"))
        self.assertEqual(lost.exception.code, "missing_evidence")
        flow = self.flow
        saved = json.loads((flow.state.directory / "state.json").read_text())
        failure = saved["gates"][-1]
        self.assertFalse(failure["passed"])
        self.assertEqual(failure["gate"], "TEST INVENTORY")
        evidence = failure["evidence"]
        self.assertIn(flow.shown(evidence), str(lost.exception))
        self.assertTrue((flow.state.directory / evidence / "baseline-inventory").is_dir())
        self.assertTrue(any(g["gate"] == "ALL" and g["passed"] and g["evidence"] == evidence
                            for g in saved["gates"]))
        self.assertFalse(any(g["evidence"] == evidence for point in saved.get("quality_checkpoints", {}).values()
                             for g in point["records"]))
        self.assertEqual(saved["corrections"], 0)
        self.missing = False
        flow.advance()
        self.assertEqual(flow.data["stage"], "FINAL_APPROVAL_REQUIRED")
        latest = candidate_views.latest_gates(flow.data, failure["candidate"])
        self.assertNotIn("TEST INVENTORY", latest)
        self.assertNotEqual(latest["ALL"]["evidence"], evidence)

    def test_method_identity_does_not_let_two_test_classes_swap_assertions(self):
        from verrun.policy.relocations import check_tests
        second = TEST.replace("RateTest", "PriceTest")
        other = TARGET.replace("RateTest", "PriceTest")
        (self.root / second).write_text(BODY.replace("RateTest", "PriceTest").replace("42", "99"))
        moves = [{"from": dict(location("domain"), owner="shop." + name),
                  "to": [dict(location("web"), owner="shop." + name)]} for name in ("RateTest", "PriceTest")]
        detail = dict(test_moves=moves, test_files=[TEST, TARGET, second, other], verification="preserve",
                      delete_files=[TEST, second], implementation_files=[OLD])
        edits = {TEST: "", second: "", TARGET: BODY.replace("42", "99"), other: BODY.replace("RateTest", "PriceTest")}
        cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        with self.assertRaisesRegex(Blocked, "assertions"):
            check_tests(self.root, cfg, detail, edits)

    def test_kotlin_multiline_expressions_cannot_lose_the_last_assertion(self):
        from verrun.technologies._jvm_test_rules import transferred_methods
        source = "class Example {\n @Test fun `value stays`() = assertAll { assertNotNull(price()) }\n"
        self.assertTrue(transferred_methods("Example.kt", source + "}"))
        self.assertEqual(transferred_methods("Example.kt", source + "  .also { assertEquals(42, price()) }\n}"), {})

    def test_moving_a_test_cannot_drop_or_weaken_its_helper(self):
        from verrun.policy.relocations import check_tests
        helper = "void check(int value) { assertEquals(42, value); }"
        source = BODY.replace("    @Test", "    " + helper + "\n    @Test").replace("assertEquals(42, new", "check(new")
        (self.root / TEST).write_text(source)
        moves = [{"from": location("domain"), "to": [location("web")]}]
        detail = dict(test_moves=moves, test_files=[TEST, TARGET], verification="preserve",
                      delete_files=[TEST], implementation_files=[OLD])
        cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        check_tests(self.root, cfg, detail, {TEST: "", TARGET: source})
        for changed in ("void check(int value) {}", helper.replace("42", "0")):
            with self.subTest(changed=changed), self.assertRaisesRegex(Blocked, "assertions"):
                check_tests(self.root, cfg, detail, {TEST: "", TARGET: source.replace(helper, changed)})

    def test_owner_can_change_on_a_split_without_weakening_a_helper_or_changing_an_import(self):
        from verrun.technologies._jvm_test_rules import transferred_methods
        original = BODY.replace("class RateTest", "import shop.Rate;\nclass RateTest").replace(
            "    @Test", '    String label() { return "RateTest"; }\n    @Test void other() {}\n    @Test')
        moved = original.replace("package shop;", "package shop.next;").replace(
            "class RateTest", "class PartTest").replace("    @Test void other() {}\n", "")
        prior = transferred_methods("RateTest.java", original)[("shop.RateTest", "net")]

        def transferred(source):
            return transferred_methods("PartTest.java", source)[("shop.next.PartTest", "net")]

        self.assertEqual(prior, transferred(moved))
        self.assertNotEqual(prior, transferred(moved.replace('"RateTest"', '"PartTest"')))
        self.assertNotEqual(prior, transferred(moved.replace("import shop.", "import fake.")))

    def test_kotlin_helper_and_comment_do_not_hide_a_continuation(self):
        from verrun.technologies._jvm_test_rules import transferred_methods
        test = "class RateTest {\n @Test fun net() { assertEquals(expected(), rate()) }\n // helper\n"
        source = test + " private fun expected() = 42\n}"
        key = ("RateTest", "net")
        initial = transferred_methods("RateTest.kt", source)
        self.assertIn(key, initial)
        self.assertNotEqual(initial, transferred_methods("RateTest.kt", source.replace("42", "0")))
        expression = "class RateTest {\n @Test fun net() = assertAll { check() }\n // then\n .also { check() }\n}"
        self.assertEqual(transferred_methods("RateTest.kt", expression), {})

    def test_same_module_move_needs_the_exact_reconciled_report_and_method(self):
        from verrun import class_evidence
        from verrun.evidence.inventory import MethodId, reconcile_test_moves
        method = MethodId("web", "shop.RateTest", "net")
        before = {"ALL-unit": {method: 1}}
        after = {"ALL-it": {method: 1}}
        expected = {class_evidence.RequiredClass(TARGET, "ALL-it", "web", method.owner)}
        move = [{"from": dict(location("web"), group="ALL-unit"), "to": [dict(location("web"), group="ALL-it")]}]
        (_, targets), = reconcile_test_moves(before, after, move)
        self.assertFalse(class_evidence.confirmed(expected, before, after))
        self.assertTrue(class_evidence.confirmed(expected, before, after, transferred=targets))
        for wrong in (("ALL-unit", method), ("ALL-it", MethodId("web", "shop.RateTest", "other"))):
            self.assertFalse(class_evidence.confirmed(expected, before, after, transferred={wrong}))

    def test_direct_green_checks_the_deletion_before_replaying_a_checkpoint(self):
        flow = transfer(self.root, {OLD: "", NEW: ORIGINAL}, self.tests,
                        [{"from": location("domain"), "to": [location("web")]}])
        flow.approve("baseline", lambda *_: True)
        flow.advance()
        flow.approve("plan", lambda *_: True)
        flow.advance("GREEN_VERIFICATION")
        flow.quality_run("green")
        flow.data["approvals"].pop("baseline")
        with self.assertRaisesRegex(Blocked, "Source deletions need a current human scope approval"):
            flow.quality_run("green")
