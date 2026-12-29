"""Modular prompt separation, pre-refinement candidate filtering, and 14-case / 100-shuffle split matrix.

Standard library only. Uses synthetic repositories and fake providers only: no network, model or CLI calls.
"""
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import test_prompts
from verrun import (
    discovery as discovery_mod,
    intake,
    module_red,
    prompts,
    scope_advice,
    scope_dependencies,
    workflow_context,
)
from verrun.core import Blocked, enumerate_source, load_config
from verrun.technologies import _jvm_split


def _git_commit_all(root, message="fixture"):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    for cmd in (
        ["init", "-q", "--template="],
        ["add", "-f", "."],
        ["-c", "user.email=test@example.invalid", "-c", "user.name=Test",
         "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
         "commit", "-qm", message],
    ):
        subprocess.run(["git", *cmd], cwd=root, env=env, check=True, capture_output=True)


def _write_files(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _six_module_layout():
    edges = {
        "contract": [],
        "domain": ["contract"],
        "matching": ["domain"],
        "storage": ["domain"],
        "service": ["matching", "storage"],
        "api": ["service"],
    }
    return {
        "modules": list(edges),
        "build_directories": ["target"],
        "checks": [
            {
                "name": "MAVEN-VERIFY",
                "argv": ["mvn", "-B", "verify"],
                "reports": {
                    "contract-unit": "contract/target/surefire-reports/TEST-*.xml",
                    "domain-unit": "domain/target/surefire-reports/TEST-*.xml",
                    "matching-unit": "matching/target/surefire-reports/TEST-*.xml",
                    "storage-unit": "storage/target/surefire-reports/TEST-*.xml",
                    "storage-it": "storage/target/failsafe-reports/TEST-*.xml",
                    "service-unit": "service/target/surefire-reports/TEST-*.xml",
                    "api-unit": "api/target/surefire-reports/TEST-*.xml",
                    "api-it": "api/target/failsafe-reports/TEST-*.xml",
                },
            }
        ],
        "integration_reports": [
            "storage/target/failsafe-reports/TEST-*.xml",
            "api/target/failsafe-reports/TEST-*.xml",
        ],
        "migrations": [{"tool": "flyway", "locations": ["storage/src/main/resources/db/migration"]}],
        "module_layout": [
            {
                "path": mod,
                "depends_on": deps,
                "unit_sources": ["src/test"],
                "unit_reports": [f"{mod}/target/surefire-reports/TEST-*.xml"],
                **(
                    {
                        "integration_sources": ["src/it"],
                        "integration_reports": [f"{mod}/target/failsafe-reports/TEST-*.xml"],
                    }
                    if mod in ("storage", "api")
                    else {}
                ),
            }
            for mod, deps in edges.items()
        ],
    }


def _make_six_module_config(root, options):
    prefixes = ", ".join(f'"{m}/"' for m in options["modules"])
    layout_toml = []
    for row in options["module_layout"]:
        deps = ", ".join(f'"{d}"' for d in row["depends_on"])
        parts = [
            "[[quality.module_layout]]",
            f'path = "{row["path"]}"',
            f"depends_on = [{deps}]",
            'unit_sources = ["src/test"]',
            f'unit_reports = ["{row["path"]}/target/surefire-reports/TEST-*.xml"]',
        ]
        if row.get("integration_reports"):
            parts.append('integration_sources = ["src/it"]')
            parts.append(f'integration_reports = ["{row["path"]}/target/failsafe-reports/TEST-*.xml"]')
        layout_toml.append("\n".join(parts))
    reports = ", ".join(f'"{k}" = "{v}"' for k, v in options["checks"][0]["reports"].items())
    it_reports = ", ".join(f'"{r}"' for r in options["integration_reports"])
    loc = options["migrations"][0]["locations"][0]
    text = f"""
schema_version = 2
project = "six-mod"
default_pipeline = "standard"
[workspace]
files = ["CHANGELOG.md", "README.md", "pom.xml"]
prefixes = [{prefixes}]
[classification]
source_extensions = [".kt", ".java", ".sql"]
production_directories = ["*/src/main"]
test_directories = ["*/src/test", "*/src/it"]
documentation_extensions = [".md"]
documentation_files = ["CHANGELOG.md", "README.md"]
documentation_directories = []
[quality]
diff = ["git", "diff", "--check"]
build_directories = ["target"]
integration_reports = [{it_reports}]
[quality.red]
argv = ["mvn", "-pl", "{{module}}", "test", "-Dtest={{class}}"]
reports = "{{module}}/target/surefire-reports/TEST-*.xml"
selector_kind = "jvm_class"
failure_types = ["org.opentest4j.AssertionFailedError"]
[[quality.checks]]
name = "MAVEN-VERIFY"
argv = ["mvn", "-B", "verify"]
reports = {{ {reports} }}
[[quality.migrations]]
tool = "flyway"
locations = ["{loc}"]
{chr(10).join(layout_toml)}
"""
    _write_files(root, {".verrun/verrun.toml": text, "CHANGELOG.md": "# Log\n", "README.md": "# Six\n", "pom.xml": "<project/>\n"})
    return load_config(root / ".verrun/verrun.toml", include_local=False)


class PromptSeparationAndFilterTest(test_prompts.PromptFixture):
    def test_prompt_breakdown_separates_common_rules_role_task_and_project_evidence(self):
        detail = test_prompts.refinement()
        flow = self.flow("standard", detail, plan=True)
        flow.data.update({
            workflow_context.PROMPT_CONTEXT: workflow_context.CONTEXT_LEVEL,
            "agents": flow.read_agents(),
            "baseline": {"fingerprint": "f" * 64, "manifest": {test_prompts.TEST_FILE: {"kind": "F"}, test_prompts.PROD_FILE: {"kind": "F"}}},
        })
        binding = {"task_id": "F900", "baseline_commit": "0" * 40, "source_fingerprint": "f" * 64,
                   "plan_hash": flow.data["plan"]["sha256"], "diff_hash": None, "stage": "review"}
        bd = flow.prompt_breakdown("review", "architect", (), flow.review_context("review", "architect"))
        self.assertEqual(set(bd), {"common_rules", "role_task", "project_evidence"})
        common = "\n\n".join(bd["common_rules"])
        role = "\n\n".join(bd["role_task"])
        evidence = "\n\n".join(bd["project_evidence"])
        self.assertIn("Return verdict", common)
        self.assertIn("credential-shaped text", common)
        self.assertIn("Synthetic instructions for architect", role)
        self.assertIn("Review only this stage.", role)
        self.assertIn("Canonical specification:", evidence)
        self.assertIn("Current plan:", evidence)

    def test_single_categorized_sequence_matches_prompt_bytes_without_duplication(self):
        (self.root / "AGENTS.md").write_text("Regel æøå — ÆØÅ\n", encoding="utf-8")
        for name in test_prompts.VARIANTS:
            stage, role, pipeline, detail, plan, allowed, context = test_prompts.VARIANTS[name]
            with self.subTest(variant=name):
                task = None
                if detail is None and stage != "refine":
                    task = {"id": "F900", "directory": "tasks/F900", "spec": "SPEC.md",
                            "test_files": [test_prompts.TEST_FILE], "implementation_files": [test_prompts.PROD_FILE]}
                flow = self.flow(pipeline, detail, plan, task)
                ctx = dict(context)
                if name.startswith(test_prompts.CURRENT):
                    flow.data.update({
                        workflow_context.PROMPT_CONTEXT: workflow_context.CONTEXT_LEVEL,
                        "agents": flow.read_agents(),
                        "baseline": {"fingerprint": "f" * 64,
                                     "manifest": {test_prompts.TEST_FILE: {"kind": "F"},
                                                  test_prompts.PROD_FILE: {"kind": "F"}}},
                    })
                    ctx = self.run_context(flow, stage, role, ctx)
                if name in {"review-progress", "progress-tests", "verify-regressions"}:
                    flow.cfg["verrun"]["max_correction_iterations"] = 1
                    history = [{"round": 1, "findings": ["A space must be encoded."]}]
                    if name != "review-progress":
                        history.append({"round": 2, "findings": ["Two spaces must both be encoded."],
                                        "progress_tests": {test_prompts.TEST_FILE: "f" * 64}})
                        flow.data["correction_reason"] = "Cover repeated spaces."
                    flow.data.update(correction_history=history, review_corrections=len(history))
                if name == "tests-correction":
                    flow.data["correction_reason"] = ctx["Correct exactly this"]
                binding = {"task_id": "F900", "baseline_commit": "0" * 40, "source_fingerprint": "f" * 64,
                           "plan_hash": flow.data.get("plan", {}).get("sha256"), "diff_hash": None, "stage": stage}
                real_bytes = flow.compact_prompt(stage, role, binding, allowed, dict(ctx)).encode("utf-8")
                segments = flow.prompt_segments(stage, role, allowed, dict(ctx))
                self.assertEqual("\n\n".join(text for _, text in segments).encode("utf-8"), real_bytes)
                bd = flow.prompt_breakdown(stage, role, allowed, dict(ctx))
                all_parts = [p for parts in bd.values() for p in parts]
                self.assertEqual(len(all_parts), len(segments))
                seg_total = sum(len(p.encode("utf-8")) for p in all_parts) + 2 * (len(all_parts) - 1)
                self.assertEqual(seg_total, len(real_bytes))
                non_empty = ["\n\n".join(v).encode("utf-8") for v in bd.values() if v]
                grouped_total = sum(len(b) for b in non_empty) + 2 * (len(non_empty) - 1)
                self.assertEqual(grouped_total, len(real_bytes))

    def test_kotlin_with_python_helper_separates_read_only_and_excludes_out_of_module_test(self):
        root = self.root / "kt-py"
        _write_files(root, {
            ".verrun/verrun.toml": """
schema_version = 2
project = "kt-py"
default_pipeline = "standard"
[workspace]
files = ["pom.xml", "CHANGELOG.md"]
prefixes = ["app/", "scripts/"]
[classification]
source_extensions = [".kt", ".py"]
production_directories = ["app/src/main"]
test_directories = ["app/src/test", "scripts/tests"]
documentation_extensions = [".md"]
documentation_files = ["CHANGELOG.md"]
documentation_directories = []
[quality]
diff = ["git", "diff", "--check"]
modules = ["app"]
build_directories = ["target"]
[quality.red]
argv = ["mvn", "-pl", "{module}", "test", "-Dtest={class}"]
reports = "{module}/target/surefire-reports/TEST-*.xml"
selector_kind = "jvm_class"
failure_types = ["org.opentest4j.AssertionFailedError"]
[[quality.checks]]
name = "MAVEN"
argv = ["mvn", "verify"]
reports = { app = "app/target/surefire-reports/TEST-*.xml" }
""",
            "pom.xml": "<project/>\n",
            "CHANGELOG.md": "# Log\n",
            "app/src/main/kotlin/shop/OrderService.kt": "package shop\nclass OrderService\n",
            "app/src/test/kotlin/shop/OrderServiceTest.kt": "package shop\nclass OrderServiceTest { val s = OrderService() }\n",
            "scripts/order_sync.py": "def sync_order(): pass\n",
            "scripts/tests/test_order_sync.py": "def test_order_sync(): pass\n",
        })
        _git_commit_all(root)
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        with patch("verrun.discovery.shutil.which", return_value=None):
            suggestions, _ = discovery_mod.discovery(root, cfg, {"id": "F003", "kind": "feature"}, "Update order sync logic")
        tests, writable, read_only = workflow_context.partition_refine_suggestions(cfg, suggestions)
        self.assertIn("app/src/test/kotlin/shop/OrderServiceTest.kt", tests)
        self.assertNotIn("scripts/tests/test_order_sync.py", tests)
        self.assertIn("app/src/main/kotlin/shop/OrderService.kt", writable)
        self.assertNotIn("scripts/order_sync.py", writable)
        self.assertIn("scripts/order_sync.py", read_only)
        self.assertIn("scripts/tests/test_order_sync.py", read_only)

    def test_tracked_env_azure_is_excluded_everywhere(self):
        root = self.root / "env-azure"
        _write_files(root, {
            ".verrun/verrun.toml": """
schema_version = 2
project = "env-test"
default_pipeline = "standard"
[workspace]
files = ["CHANGELOG.md"]
prefixes = ["app/"]
[classification]
source_extensions = [".kt"]
production_directories = ["app/src/main"]
test_directories = ["app/src/test"]
documentation_extensions = [".md"]
documentation_files = ["CHANGELOG.md"]
documentation_directories = []
[quality]
diff = ["git", "diff", "--check"]
modules = ["app"]
build_directories = ["target"]
[quality.red]
argv = ["mvn", "-pl", "{module}", "test", "-Dtest={class}"]
reports = "{module}/target/surefire-reports/TEST-*.xml"
selector_kind = "jvm_class"
failure_types = ["org.opentest4j.AssertionFailedError"]
[[quality.checks]]
name = "MAVEN"
argv = ["mvn", "verify"]
reports = { app = "app/target/surefire-reports/TEST-*.xml" }
""",
            "CHANGELOG.md": "# Log\n",
            "app/.env.azure": "AZURE_TENANT_ID=synthetic-placeholder\n",
            "app/src/main/kotlin/shop/AzureClient.kt": "package shop\nclass AzureClient\n",
        })
        _git_commit_all(root)
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        names, _ = enumerate_source(root, cfg)
        self.assertFalse(any(".env" in p for p in names))
        with patch("verrun.discovery.shutil.which", return_value=None):
            suggestions, evidence = discovery_mod.discovery(root, cfg, {"id": "F004", "kind": "feature"}, "Update azure client")
        self.assertFalse(any(".env" in p for p in suggestions))
        self.assertNotIn(".env.azure", evidence)
        with self.assertRaises(Blocked):
            intake.validate_scope(root, cfg, {"paths": ["app/.env.azure"], "test_files": [], "implementation_files": [], "verification": "green"})

    def test_read_only_openapi_is_context_only_and_closed_to_writers(self):
        root = self.root / "oa-ro"
        _write_files(root, {
            ".verrun/verrun.toml": """
schema_version = 2
project = "oa-ro"
default_pipeline = "standard"
[workspace]
files = ["openapi.yaml", "CHANGELOG.md"]
prefixes = ["app/"]
[classification]
source_extensions = [".kt"]
production_directories = ["app/src/main"]
test_directories = ["app/src/test"]
documentation_extensions = [".md"]
documentation_files = ["CHANGELOG.md"]
documentation_directories = []
[contracts.openapi]
"openapi.yaml" = "read_only_input"
[quality]
diff = ["git", "diff", "--check"]
modules = ["app"]
build_directories = ["target"]
[quality.red]
argv = ["mvn", "-pl", "{module}", "test", "-Dtest={class}"]
reports = "{module}/target/surefire-reports/TEST-*.xml"
selector_kind = "jvm_class"
failure_types = ["org.opentest4j.AssertionFailedError"]
[[quality.checks]]
name = "MAVEN"
argv = ["mvn", "verify"]
reports = { app = "app/target/surefire-reports/TEST-*.xml" }
""",
            "CHANGELOG.md": "# Log\n",
            "openapi.yaml": "openapi: 3.1.0\ninfo: {title: Orders, version: '1'}\npaths:\n  /orders:\n    get:\n      operationId: listOrders\n      responses:\n        '200': {description: OK}\n",
            "app/src/main/kotlin/shop/OrderController.kt": "package shop\nclass OrderController\n",
        })
        _git_commit_all(root)
        cfg = load_config(root / ".verrun/verrun.toml", include_local=False)
        with patch("verrun.discovery.shutil.which", return_value=None):
            suggestions, evidence = discovery_mod.discovery(root, cfg, {"id": "F005", "kind": "feature"}, "Implement listOrders")
        self.assertIn("listOrders", evidence)
        _, writable, read_only = workflow_context.partition_refine_suggestions(cfg, suggestions)
        self.assertNotIn("openapi.yaml", writable)
        self.assertIn("openapi.yaml", read_only)
        intake.validate_scope(root, cfg, {"paths": ["openapi.yaml"], "test_files": [], "implementation_files": ["app/src/main/kotlin/shop/OrderController.kt"], "verification": "green"})
        with self.assertRaisesRegex(Blocked, "read_only_input"):
            intake.validate_scope(root, cfg, {"paths": [], "test_files": [], "implementation_files": ["openapi.yaml"], "verification": "green"})


class LargeDecompositionMatrixTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.opts = _six_module_layout()
        self.cfg = _make_six_module_config(self.root, self.opts)

    def test_uneven_72_files_with_same_package_matching_across_100_shuffles(self):
        files, impls, tests, mod_of = {}, [], [], {}

        def add_pair(mod, name, impl_body, test_body, test_set="test"):
            p = f"{mod}/src/main/kotlin/ex/{mod}/{name}.kt"
            t = f"{mod}/src/{test_set}/kotlin/ex/{mod}/{name}{'IT' if test_set == 'it' else 'Test'}.kt"
            files[p] = impl_body
            files[t] = test_body
            impls.append(p)
            tests.append(t)
            mod_of[p] = mod_of[t] = mod

        for i in range(4):
            add_pair("contract", f"ContractDto{i}", f"package ex.contract\ndata class ContractDto{i}(val id: String)\n",
                     f"package ex.contract\nclass ContractDto{i}Test {{ val x = ContractDto{i}(\"a\") }}\n")
        for i in range(5):
            add_pair("domain", f"DomainRule{i}", f"package ex.domain\nclass DomainRule{i}\n",
                     f"package ex.domain\nclass DomainRule{i}Test {{ val x = DomainRule{i}() }}\n")
        # 20 files in matching with NO explicit imports (same package ex.matching).
        for i in range(4):
            add_pair("matching", f"Score{i}", f"package ex.matching\nclass Score{i}(val v: Int)\n",
                     f"package ex.matching\nclass Score{i}Test {{ val s = Score{i}(1) }}\n")
        for i in range(6):
            sidx = i % 4
            add_pair("matching", f"Ranker{i}",
                     f"package ex.matching\nclass Ranker{i} {{ fun score() = Score{sidx}(1) }}\n",
                     f"package ex.matching\nclass Ranker{i}Test {{ val r = Ranker{i}() }}\n")
        mig = "storage/src/main/resources/db/migration/V2__match_index.sql"
        files[mig] = "CREATE TABLE match_idx (id INT PRIMARY KEY);\n"
        impls.append(mig)
        mod_of[mig] = "storage"
        it_st = "storage/src/it/kotlin/ex/storage/StorageRepositoryIT.kt"
        files[it_st] = "package ex.storage\nclass StorageRepositoryIT { val r = StoreRepo0() }\n"
        tests.append(it_st)
        mod_of[it_st] = "storage"
        for i in range(5):
            add_pair("storage", f"StoreRepo{i}", f"package ex.storage\nclass StoreRepo{i}\n",
                     f"package ex.storage\nclass StoreRepo{i}Test {{ val r = StoreRepo{i}() }}\n")
        for i in range(6):
            add_pair("service", f"MatchSvc{i}", f"package ex.service\nclass MatchSvc{i}\n",
                     f"package ex.service\nclass MatchSvc{i}Test {{ val s = MatchSvc{i}() }}\n")
        it_api = "api/src/it/kotlin/ex/api/MatchApiIT.kt"
        files[it_api] = "package ex.api\nclass MatchApiIT { val c = MatchCtrl0() }\n"
        tests.append(it_api)
        mod_of[it_api] = "api"
        for i in range(4):
            add_pair("api", f"MatchCtrl{i}", f"package ex.api\nclass MatchCtrl{i}\n",
                     f"package ex.api\nclass MatchCtrl{i}Test {{ val c = MatchCtrl{i}() }}\n")
        p_last = "api/src/main/kotlin/ex/api/MatchMapper.kt"
        files[p_last] = "package ex.api\nclass MatchMapper\n"
        impls.append(p_last)
        mod_of[p_last] = "api"

        _write_files(self.root, files)
        _git_commit_all(self.root)
        self.assertEqual(len(impls) + len(tests), 72)

        edges = _jvm_split.imports(files)
        self.assertGreater(len(edges), 0)
        rng = random.Random(60)
        all_files = impls + tests
        seen_parts, seen_advice = set(), set()
        for _ in range(100):
            shuffled = list(all_files)
            i_shuf, t_shuf = list(impls), list(tests)
            rng.shuffle(shuffled)
            rng.shuffle(i_shuf)
            rng.shuffle(t_shuf)
            parts = scope_dependencies.order(shuffled, set(tests), self.opts, scope_advice.PART_SIZE, imports=edges)
            seen_parts.add(json.dumps(parts))
            advice = intake.scope_suggestion(self.root, self.cfg, {"implementation_files": i_shuf, "test_files": t_shuf})
            seen_advice.add(advice)
            self.assertIn("No tasks created", advice)
            self.assertIn("Part 1", advice)
            scope_dependencies.check_integration_evidence(parts, set(tests), self.opts, {it_st, it_api})
            scope_dependencies.check_migrations(parts, self.opts, set(), {it_st, it_api})

        self.assertEqual(len(seen_parts), 1, "100 shuffles must yield identical part ordering")
        self.assertEqual(len(seen_advice), 1, "100 shuffles must yield identical advice text")
        parts = json.loads(next(iter(seen_parts)))
        flat = [p for part in parts for p in part]
        self.assertEqual(sorted(flat), sorted(all_files))
        self.assertEqual(len(flat), len(set(flat)))
        part_of = {p: i for i, part in enumerate(parts) for p in part}
        span = lambda m: (min(part_of[p] for p in all_files if mod_of[p] == m),
                          max(part_of[p] for p in all_files if mod_of[p] == m))
        self.assertLessEqual(span("contract")[1], span("domain")[0])
        self.assertLessEqual(span("domain")[1], span("matching")[0])
        self.assertLessEqual(span("domain")[1], span("storage")[0])
        self.assertLessEqual(span("matching")[1], span("service")[0])
        self.assertLessEqual(span("storage")[1], span("service")[0])
        self.assertLessEqual(span("service")[1], span("api")[0])
        for i in range(6):
            ranker = f"matching/src/main/kotlin/ex/matching/Ranker{i}.kt"
            score = f"matching/src/main/kotlin/ex/matching/Score{i % 4}.kt"
            self.assertLessEqual(part_of[score], part_of[ranker])
        self.assertTrue(all(any(p in impls for p in part) and len(part) <= scope_advice.PART_SIZE for part in parts))

    def test_wrong_report_module_and_indivisible_cycle_clarify_consistently(self):
        bad_opts = _six_module_layout()
        bad_opts["integration_reports"] = ["api/target/failsafe-reports/TEST-*.xml"]
        bad_opts["checks"][0]["reports"].pop("storage-it")
        bad_opts["module_layout"][3].pop("integration_reports", None)
        bad_opts["module_layout"][3].pop("integration_sources", None)
        with self.assertRaisesRegex(scope_dependencies.Unclear, "integration report group"):
            scope_dependencies.check_integration_evidence(
                [["storage/src/main/kotlin/S.kt", "storage/src/it/kotlin/SIT.kt"]],
                {"storage/src/it/kotlin/SIT.kt"},
                bad_opts,
                {"storage/src/it/kotlin/SIT.kt"},
            )

        cyc = {}
        for i in range(9):
            nxt = (i + 1) % 9
            cyc[f"matching/src/main/kotlin/ex/matching/Node{i}.kt"] = f"package ex.matching\nclass Node{i} {{ fun next() = Node{nxt}() }}\n"
            cyc[f"matching/src/test/kotlin/ex/matching/Node{i}Test.kt"] = f"package ex.matching\nclass Node{i}Test {{ val n = Node{i}() }}\n"
        edges = _jvm_split.imports(cyc)
        all18 = sorted(cyc)
        tests18 = {p for p in all18 if "/src/test/" in p}
        opts = {"modules": ["matching"], "module_layout": [{"path": "matching", "depends_on": []}]}
        msgs = set()
        rng = random.Random(60)
        for _ in range(100):
            s = list(all18)
            rng.shuffle(s)
            with self.assertRaises(scope_dependencies.Unclear) as ctx:
                scope_dependencies.order(s, tests18, opts, scope_advice.PART_SIZE, imports=edges)
            msgs.add(str(ctx.exception))
        self.assertEqual(len(msgs), 1)
        self.assertIn("18 files", next(iter(msgs)))

    def test_private_type_in_same_package_and_cross_package_naked_mention(self):
        sources = {
            "a/One.kt": "package ex\nprivate class Helper\nclass PublicOne\n",
            "a/Two.kt": "package ex\nprivate class Helper\nclass PublicTwo { val p = PublicOne(); val h = Helper() }\n",
            "b/Other.kt": "package other\n// import ex.PublicOne\nclass Other { val x: PublicOne? = null }\n",
        }
        edges = _jvm_split.imports(sources)
        self.assertEqual(edges, {("a/Two.kt", "a/One.kt")})

    def test_import_alias_does_not_shadow_local_type_and_dual_wildcards_raise_ambiguous(self):
        sources = {
            "ex/Z.kt": "package ex\nclass Z\n",
            "ex/A.kt": "package ex\nimport vendor.Z as VZ\nclass A(val local: Z, val vendor: VZ)\n",
        }
        edges = _jvm_split.imports(sources)
        self.assertEqual(edges, {("ex/A.kt", "ex/Z.kt")})
        units = scope_dependencies.parse("## Dependencies\n- unit a: ex/A.kt\n- unit z: ex/Z.kt")
        self.assertEqual(
            scope_dependencies.order(["ex/A.kt", "ex/Z.kt"], set(), {}, 1, units=units, imports=edges),
            [["ex/Z.kt"], ["ex/A.kt"]],
        )
        with_vendor = {**sources, "vendor/Z.kt": "package vendor\nclass Z\n"}
        vendor_edges = _jvm_split.imports(with_vendor)
        self.assertEqual(vendor_edges, {("ex/A.kt", "ex/Z.kt"), ("ex/A.kt", "vendor/Z.kt")})

        ambiguous = {
            "p1/Box.kt": "package p1\nclass Box\n",
            "p2/Box.kt": "package p2\nclass Box\n",
            "app/Use.kt": "package app\nimport p1.*\nimport p2.*\nclass Use(val b: Box)\n",
        }
        with self.assertRaises(_jvm_split.AmbiguousImport):
            _jvm_split.imports(ambiguous)

    def test_canonical_integration_classification_mandatory_reports_and_failsafe_only_unit_rejection(self):
        failsafe_only = {
            "modules": ["app"],
            "build_directories": ["target"],
            "checks": [{"name": "IT", "argv": ["mvn", "verify"],
                        "reports": {"app-it": "app/target/failsafe-reports/TEST-*.xml"}}],
            "integration_reports": ["app/target/failsafe-reports/TEST-*.xml"],
            "module_layout": [{"path": "app", "depends_on": [],
                               "integration_sources": ["src/it"],
                               "integration_reports": ["app/target/failsafe-reports/TEST-*.xml"]}],
        }
        surefire_only = {
            "modules": ["app"],
            "build_directories": ["target"],
            "checks": [{"name": "UNIT", "argv": ["mvn", "test"],
                        "reports": {"app-unit": "app/target/surefire-reports/TEST-*.xml"}}],
            "module_layout": [{"path": "app", "depends_on": [],
                               "unit_sources": ["src/test"],
                               "unit_reports": ["app/target/surefire-reports/TEST-*.xml"]}],
        }
        # Canonical classification: OrderIntegrationTest in src/test is unit; ITOrder, OrderITCase, and src/it are IT.
        self.assertFalse(module_red.integration_test("app/src/test/kotlin/ex/OrderIntegrationTest.kt"))
        self.assertTrue(module_red.integration_test("app/src/test/kotlin/ex/ITOrder.kt"))
        self.assertTrue(module_red.integration_test("app/src/test/kotlin/ex/OrderITCase.kt"))
        self.assertTrue(module_red.integration_test("app/src/it/kotlin/ex/OrderIntegrationTest.kt"))

        # Ordinary unit tests and src/test/*IntegrationTest.kt fail when only Failsafe exists.
        for unit_test in ("app/src/test/kotlin/ex/OrderTest.kt",
                          "app/src/test/kotlin/ex/OrderIntegrationTest.kt"):
            with self.subTest(unit_test=unit_test), self.assertRaises(scope_dependencies.Unclear):
                scope_dependencies.check_integration_evidence(
                    [["app/src/main/kotlin/ex/Order.kt", unit_test]], {unit_test}, failsafe_only, set())
            scope_dependencies.check_integration_evidence(
                [["app/src/main/kotlin/ex/Order.kt", unit_test]], {unit_test}, surefire_only, set())

        # Canonical integration tests pass with Failsafe and fail with Surefire-only.
        for it_test in ("app/src/test/kotlin/ex/ITOrder.kt",
                        "app/src/test/kotlin/ex/OrderITCase.kt",
                        "app/src/it/kotlin/ex/OrderIntegrationTest.kt"):
            with self.subTest(it_test=it_test):
                scope_dependencies.check_integration_evidence(
                    [["app/src/main/kotlin/ex/Order.kt", it_test]], {it_test}, failsafe_only)
                with self.assertRaises(scope_dependencies.Unclear):
                    scope_dependencies.check_integration_evidence(
                        [["app/src/main/kotlin/ex/Order.kt", it_test]], {it_test}, surefire_only)

        # Non-mandatory check (when = "production") does NOT provide mandatory integration evidence.
        non_mandatory = _six_module_layout()
        non_mandatory["checks"][0]["when"] = "production"
        with self.assertRaises(scope_dependencies.Unclear):
            scope_dependencies.check_integration_evidence(
                [["storage/src/main/kotlin/S.kt", "storage/src/it/kotlin/StorageIT.kt"]],
                {"storage/src/it/kotlin/StorageIT.kt"}, non_mandatory,
                {"storage/src/it/kotlin/StorageIT.kt"})
        with self.assertRaises(scope_dependencies.Unclear):
            scope_dependencies.check_migrations(
                [["storage/src/main/resources/db/migration/V2__x.sql", "storage/src/it/kotlin/StorageIT.kt"]],
                non_mandatory, set(), {"storage/src/it/kotlin/StorageIT.kt"})

    def test_nonexistent_tests_without_explicit_units_or_relations_are_never_guessed_by_basename(self):
        names = list("ABCDEFGZ")
        sources = {
            f"m/src/main/kotlin/ex/{n}.kt": (
                "package ex\nclass A(val z: Z)\n" if n == "A" else f"package ex\nclass {n}\n"
            )
            for n in names
        }
        impls = sorted(sources)
        tests = [f"m/src/test/kotlin/ex/{n}Test.kt" for n in names]
        sources.update({t: None for t in tests})
        edges = _jvm_split.imports(sources)
        self.assertEqual(edges, {("m/src/main/kotlin/ex/A.kt", "m/src/main/kotlin/ex/Z.kt")})
        opts = {"modules": ["m"], "module_layout": [{"path": "m", "depends_on": []}]}
        with self.assertRaises(scope_dependencies.Unclear):
            scope_dependencies.order(impls + tests, set(tests), opts, scope_advice.PART_SIZE, imports=edges)

    def test_qualified_package_reference_does_not_match_same_package_member_as_free_name(self):
        sources = {
            "x/Box.kt": "package x\nclass Box\n",
            "y/Box.kt": "package y\nclass Box\n",
            "x/BoxTest.kt": "package x\nclass BoxTest { val b = y.Box() }\n",
        }
        self.assertEqual(_jvm_split.imports(sources), {("x/BoxTest.kt", "y/Box.kt")})

        # Unknown receiver must not match same-package Box as a free name.
        unknown = {
            "x/Box.kt": "package x\nclass Box\n",
            "x/BoxTest.kt": "package x\nclass BoxTest { val b = other.Box() }\n",
        }
        self.assertEqual(_jvm_split.imports(unknown), set())

        # Duplicate qualified type raises AmbiguousImport.
        dup_y = {**sources, "y2/Box.kt": "package y\nclass Box\n"}
        with self.assertRaises(_jvm_split.AmbiguousImport):
            _jvm_split.imports(dup_y)

        # Local object y shadowing package y is ambiguous: abstain/raise, never guess y/Box.kt silently.
        shadowed = {**sources, "x/Y.kt": "package x\nobject y { fun Box() = 1 }\n"}
        with self.assertRaises(_jvm_split.AmbiguousImport):
            _jvm_split.imports(shadowed)

    def test_mutually_dependent_targets_with_test_and_fourteen_independent_classes_order_cleanly(self):
        sources = {
            "m/src/main/kotlin/ex/A.kt": "package ex\nclass A(val b: B)\n",
            "m/src/main/kotlin/ex/B.kt": "package ex\nclass B(val a: A)\n",
            "m/src/test/kotlin/ex/ABTest.kt": "package ex\nclass ABTest { val a = A(B(null!!)); val b = B(a) }\n",
        }
        for i in range(14):
            sources[f"m/src/main/kotlin/ex/C{i}.kt"] = f"package ex\nclass C{i}\n"
        paths = sorted(sources)
        tests = {"m/src/test/kotlin/ex/ABTest.kt"}
        opts = {"modules": ["m"], "module_layout": [{"path": "m", "depends_on": []}]}
        parts = scope_dependencies.order(paths, tests, opts, scope_advice.PART_SIZE, imports=_jvm_split.imports(sources))
        flat = [p for part in parts for p in part]
        self.assertEqual(sorted(flat), paths)
        self.assertEqual(len(flat), len(set(flat)))
        self.assertTrue(all(len(part) <= scope_advice.PART_SIZE and any(p not in tests for p in part) for part in parts))
        part_of = {p: i for i, part in enumerate(parts) for p in part}
        self.assertEqual(part_of["m/src/main/kotlin/ex/A.kt"], part_of["m/src/main/kotlin/ex/B.kt"])
        self.assertEqual(part_of["m/src/main/kotlin/ex/A.kt"], part_of["m/src/test/kotlin/ex/ABTest.kt"])

    def test_root_maven_surefire_only_rejects_integration_test_and_accepts_with_failsafe(self):
        root_surefire_only = {
            "build_directories": ["target"],
            "checks": [{"name": "MAVEN", "argv": ["mvn", "test"],
                        "reports": {"unit": "target/surefire-reports/TEST-*.xml"}}],
        }
        it_path = "src/it/kotlin/pkg/OrderIT.kt"
        with self.assertRaises(scope_dependencies.Unclear):
            scope_dependencies.check_integration_evidence(
                [["src/main/kotlin/pkg/Order.kt", it_path]], {it_path}, root_surefire_only)

        mig_opts = {**root_surefire_only, "migrations": [{"tool": "flyway", "locations": ["src/main/resources/db/migration"]}]}
        with self.assertRaises(scope_dependencies.Unclear):
            scope_dependencies.check_migrations(
                [["src/main/resources/db/migration/V1__init.sql", it_path]], mig_opts, set(), {it_path})

        root_with_failsafe = {
            "build_directories": ["target"],
            "checks": [{"name": "MAVEN", "argv": ["mvn", "verify"],
                        "reports": {"unit": "target/surefire-reports/TEST-*.xml",
                                    "it": "target/failsafe-reports/TEST-*.xml"}}],
        }
        scope_dependencies.check_integration_evidence(
            [["src/main/kotlin/pkg/Order.kt", it_path]], {it_path}, root_with_failsafe)

        # End-to-end intake.scope_suggestion on a root Maven repo (>15 files, Surefire-only).
        root_repo = self.root / "root-mvn"
        _write_files(root_repo, {
            ".verrun/verrun.toml": """
schema_version = 2
project = "root-mvn"
default_pipeline = "standard"
[workspace]
files = ["pom.xml", "CHANGELOG.md"]
prefixes = ["src/"]
[classification]
source_extensions = [".kt"]
production_directories = ["src/main"]
test_directories = ["src/test", "src/it"]
documentation_extensions = [".md"]
documentation_files = ["CHANGELOG.md"]
documentation_directories = []
[quality]
diff = ["git", "diff", "--check"]
build_directories = ["target"]
[quality.red]
argv = ["mvn", "test", "-Dtest={class}"]
reports = "target/surefire-reports/TEST-*.xml"
selector_kind = "jvm_class"
failure_types = ["org.opentest4j.AssertionFailedError"]
[[quality.checks]]
name = "MAVEN"
argv = ["mvn", "test"]
reports = { unit = "target/surefire-reports/TEST-*.xml" }
""",
            "pom.xml": "<project/>\n",
            "CHANGELOG.md": "# Log\n",
            **{f"src/main/kotlin/pkg/Mod{i}.kt": f"package pkg\nclass Mod{i}\n" for i in range(8)},
            **{f"src/test/kotlin/pkg/Mod{i}Test.kt": f"package pkg\nclass Mod{i}Test {{ val x = Mod{i}() }}\n" for i in range(8)},
            it_path: "package pkg\nclass OrderIT { val x = Mod0() }\n",
        })
        _git_commit_all(root_repo)
        cfg = load_config(root_repo / ".verrun/verrun.toml", include_local=False)
        advice = intake.scope_suggestion(root_repo, cfg, {
            "implementation_files": [f"src/main/kotlin/pkg/Mod{i}.kt" for i in range(8)],
            "test_files": [f"src/test/kotlin/pkg/Mod{i}Test.kt" for i in range(8)] + [it_path],
        })
        self.assertTrue(advice.startswith("No split suggested."), advice)

    def test_refine_before_whole_lines_once_and_plan_files_insert_without_append_only(self):
        self.assertIn("before (exact whole lines together once)", prompts.read("refine"))
        plan_files = prompts.read("plan-files")
        self.assertNotIn("append only", plan_files.casefold())
        self.assertIn("without changing existing lines", plan_files)


if __name__ == "__main__":
    unittest.main()
