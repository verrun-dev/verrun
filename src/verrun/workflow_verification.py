"""Verification for the task workflow."""
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile
import threading
from .policy.candidate import deleted_files
from .cli import cli
from .core import Blocked, VerrunError, atomic_write, json_sha, now, read_manifest, require, safe_path, sha
from . import baseline_cache, checkpoints, class_evidence, migrations, openapi, progress, targeted_green
from . import feature_evidence, green_requirements, integration_failure, migration_evidence, module_red
from . import verification_coverage as coverage
from .build_profiles import red_setup_problem
from .intake import declared_suite_name
from .check import TreeQuality, tree_changes, validate_permit
from .core import derived_owner, writer_edits
from .quality import (Quality, approved_text, ignore_build_outputs, needs_new_test_method, new_test_method_files,
                      red_file, red_file_new, required)
from .providers import redact
from .log_safety import printable
from .rules import OWNER
from .task_views.stop_decisions import Stop
from .verification import TESTS_FIRST, build_workspace, run_decisions, run_evidence, single_red, skips
from .test_selectors import SELECTOR_KINDS

# A replacement GREEN runner owns its checks and receives the complete edit set.
BUILTIN_GREEN = Quality.green


def whitespace_line(records, names):
    """The whitespace checks, one per changed file, as one line: how many passed, or which files did not."""
    failed = [names[number] if (number := int(item["gate"][5:]) - 1) < len(names) else item["gate"]
              for item in records if not item["passed"]]
    if failed:
        return f"whitespace · failed · {', '.join(failed)}"
    return f"whitespace · passed · {len(records)} file{'s' * (len(records) != 1)}"


def failure_text(item):
    """One failed test: its class, name, whether it failed an assertion or stopped on an error, and why."""
    suite, test = item.get("suite"), printable(item["test"])
    name = test if not suite or item["test"] == suite else f"{printable(suite)} · {test}"
    return (f"{name} ({printable(item.get('kind', 'failure'))} {printable(item.get('type') or 'unknown type')}): "
            f"{printable(item.get('message', ''), keep=chr(10) + chr(9))}")

def first_failure(record):
    found = (record.get("failure_details") or [None])[0]
    return failure_text(found) if found else None

TESTS_FIRST_STAGE = "preview"

def tests_first_record(record, suite, source):
    """A record of Quality.red as the run of the new tests before implementation: a marker-free result.

    It is not RED evidence: the expected_red verdict, the red_tests and the assertions of the record are dropped."""
    details = record.get("failure_details") or []
    named = [*(record.get("assertions") or []),
             *(item.get("test") for item in details if item.get("kind", "failure") in ("failure", "error"))]
    names = list(dict.fromkeys(name for name in named if name))
    counts = {key: record.get(key) for key in ("tests", "failures", "errors")}
    counted = all(type(value) is int for value in counts.values())
    result = {key: value for key, value in record.items() if key not in ("red_tests", "assertions", "passed")}
    result.update(gate=TESTS_FIRST, not_passed=names, suite=suite, suite_source=source)
    if record.get("environment_failure"):
        outcome = "not run"
        result["reason"] = "a build environment failure was recognised"
    elif (record.get("exit_code") == 0 and counted and counts["tests"] > 0
          and counts["failures"] == counts["errors"] == 0 and not record.get("skipped")):
        outcome = "passed"
    else:
        outcome = "failed"
        if not counted or counts["tests"] == 0:
            result["no_report"] = True
            if record.get("test_diagnostic"):
                result["reason"] = "No tests ran. " + record["test_diagnostic"]
        elif record.get("skipped"):
            result["reason"] = (f"{record['skipped']} skipped, {counts['failures']} failed, "
                                f"{counts['errors']} in error out of {counts['tests']} tests.")
    result.update(outcome=outcome, passed=outcome == "passed")
    return result

def tests_first_skipped(reason, suite=None, source=None):
    """The record of a run of the new tests that could not be made, with the reason."""
    return {"gate": TESTS_FIRST, "passed": False, "outcome": "not run", "reason": reason, "not_passed": [],
            "suite": suite, "suite_source": source}

def tests_first_fact_text(gate):
    """One line for the writers and the final reviewer: what the new tests did on the approved source."""
    outcome, suite = gate.get("outcome"), gate.get("suite") or "the new tests"
    basis = "on the approved source with only the test changes"
    if outcome == "not run":
        return f"not run: {gate.get('reason') or 'no reason recorded'}"
    if outcome == "passed":
        return (f"all {gate.get('tests')} new tests of {suite} passed {basis} (exit {gate.get('exit_code')}); "
                f"evidence {gate.get('evidence')}")
    if gate.get("reason"):
        return f"Preview {basis}. {gate['reason']} See {gate.get('evidence')}."
    if gate.get("no_report"):
        return (f"no test report from {suite} {basis} (exit {gate.get('exit_code')}); the tests may not build or "
                f"load without the production change; evidence {gate.get('evidence')}")
    names = gate.get("not_passed") or []
    shown = (", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
             if names else "none named in the report")
    return (f"{gate.get('failures')} failed and {gate.get('errors')} in error of {gate.get('tests')} tests of "
            f"{suite} {basis} (exit {gate.get('exit_code')}); did not pass: {shown}; evidence {gate.get('evidence')}")

def snapshot_mode(manifest, name):
    """Preserve the baseline executable bit for both writer and derived edits."""
    return 0o700 if manifest.get(name, {}).get("kind") == "X" else 0o600

def parallel_green(candidate, quality, baseline, original):
    """Stop the other build on failure or interruption, then join both before removing their copies."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {}
        try:
            quality.cancel = threading.Event()
            original.cancel = threading.Event()
            changed = pool.submit(candidate)
            jobs[changed] = quality
            unchanged = pool.submit(baseline)
            jobs[unchanged] = original
            for job in as_completed(jobs):
                result = job.result()
                if job is changed and not run_decisions.needs_inventory(result, quality.inventories):
                    return result, None
            return changed.result(), unchanged.result()
        finally:
            # Quality installs a new cancellation event after runtime discovery. An interruption
            # can arrive before that point, so signal the active event until the worker exits.
            pending = {job for job in jobs if not job.done() and not job.cancel()}
            while pending:
                for job in pending:
                    if jobs[job].cancel is not None:
                        jobs[job].cancel.set()
                _, pending = wait(pending, timeout=0.05)
            quality.cancel = original.cancel = None


class Verification:
    def integration_coverage(self, edits, *, migration=False):
        options = self.cfg["quality"]
        manifest = self.data["baseline"]["manifest"]
        return coverage.task_coverage(self.root, options, manifest, edits, self.task, migration=migration)

    def check_migration_setup(self):
        """Recheck the current scope on resume or expansion. GREEN still inspects the actual edits."""
        options = self.cfg["quality"]
        files = self.task.get("implementation_files") or ()
        manifest = self.data["baseline"]["manifest"]
        migration_evidence.require_registered_sql(self.root, options, manifest, planned=files)
        paths = migrations.registered_scope(self.root, options, manifest, planned=files)
        if paths:
            integration = self.integration_coverage({}, migration=True)
            checks = [check for check in options["checks"] if required(check, self.task)]
            if problem := integration.setup_problem(checks):
                raise Blocked(f"CONFIGURATION_REQUIRED: {paths[0]} needs integration evidence. "
                              f"Check .verrun/verrun.toml. {problem}", code="configuration_required")

    def migration_gate(self, edits, *, ask=False):
        base = self.data["baseline"]
        options = self.cfg["quality"]
        migration_evidence.require_registered_sql(self.root, options, base["manifest"], edits=edits)
        changed, destructive = migrations.inspect(self.root, options, base["manifest"], edits)
        if destructive:
            require((self.data.get("refinement") or {}).get("risk") == "deep",
                    "Destructive migrations require an approved deep task")
            # A new Liquibase changeSet may invoke an existing script. It is an input to consent,
            # never an edit or an extension of the writer's scope.
            referenced = sorted(set(destructive) - set(changed))
            files = {name: sha(edits[name].encode()) for name in changed}
            files.update({name: base["manifest"][name]["sha256"] for name in referenced})
            binding = {**self.binding(), "policy_hash": self.data["policy_hash"], "destructive": destructive,
                       "files": files}
            approval = {"actor": OWNER, "binding": binding}
            saved = self.data.get("destructive_migration_approval", {})
            if any(saved.get(key) != value for key, value in approval.items()):
                require(ask and self.confirm_destructive_migration is not None,
                        "Destructive migration requires explicit owner consent for the exact SQL and changelog")
                require(self.has_approval("baseline") and (not self.planned() or self.has_approval("plan")),
                        "An approved deep scope and plan are required before consenting to destructive SQL")
                diff = self.diff_text(changed)
                require(diff, "The migration diff cannot be safely shown for owner consent")
                for name in referenced:
                    source = migrations.approved_source(self.root, base["manifest"], name)
                    diff += f"\nExisting migration referenced by this change: {name}\n{source}\n"
                require(diff == redact(diff), "The migration diff cannot be safely shown for owner consent")
                candidate = self.candidate_hash()
                require(self.confirm_destructive_migration(binding, diff) is True,
                        "Owner consent for the destructive migration was declined")
                require(self.candidate_hash() == candidate, "The migration candidate changed during owner confirmation")
                for name in referenced:
                    migrations.approved_source(self.root, base["manifest"], name)
                self.data["destructive_migration_approval"] = {**approval, "at": now()}
                self.state.save()
        return bool(changed)

    def checked_quality_records(self, checkpoint, *, stage=None, candidate=None, passing=None, refresh_legacy=False):
        records = checkpoints.checked_records(self.state.directory, checkpoint, self.data["baseline"]["commit"],
                                              self.data["policy_hash"], stage=stage, candidate=candidate,
                                              complete=isinstance(self.quality, Quality),
                                              allow_skipped=skips.allowed(self.cfg) and not self.preserve_route(),
                                              passing=stage in {"red", "green"} if passing is None else passing)
        if stage == "green":
            evidence = safe_path(self.state.directory, records[0]["evidence"])
            require(all(isinstance(r.get("baseline_inventory", {}), dict) for r in records),
                    "Invalid baseline test inventory in GREEN checkpoint")
            # Only a build can replace an older, intact, count-only checkpoint. Never reuse it for review.
            if refresh_legacy and run_decisions.needs_new_build(checkpoint, (
                    run_decisions.ProofRequirement(file=class_evidence.PROOF, field="required_classes",
                                                   required=lambda: self.required_test_classes(records=records)),
                    run_decisions.ProofRequirement(file=feature_evidence.PYTHON_PROOF,
                                                   required=self.python_proof_inputs),
                    run_decisions.ProofRequirement(field="method_files", required=self.needs_method_files))):
                return None
            self.check_feature_tests(records, evidence)
        return records

    def needs_method_files(self):
        proof = self.new_method_scope()
        return bool(proof and proof.scoped_files is not None)

    def required_test_classes(self, detail=None, *, records=(), added_sources=None):
        """Check a proposed scope without applying it, or the active scope at GREEN."""
        options = self.cfg["quality"]
        task = self.task
        if detail is not None:
            rules = options.get("test_classes")
            if not rules or detail.get("outcome") != "ready":
                return set()
            task = {"kind": task["kind"], "verification": detail["verification"], "test_files": detail["test_files"]}
            return class_evidence.expected(rules, task, self.data["baseline"]["manifest"])
        manifest = self.data["baseline"]["manifest"]
        if added_sources is None:
            added_sources = feature_evidence.added_test_sources(self.root, manifest, self.green_test_additions())
        return green_requirements.required_classes(options, task, manifest, writer_edits(self.data), added_sources, records)

    def green_test_additions(self):
        """The built-in inventory covers writer additions, excluding engine-owned replacements."""
        if class_evidence.class_test_scope(self.task) and isinstance(self.quality, Quality):
            return self.tests_before_updates()
        return {}

    def python_proof_inputs(self):
        """Use the same Python obligations on build and replay. A reportless check cannot prove discovery."""
        if not any(path.endswith(".py") for path in self.task.get("test_files") or ()):
            return None
        if not isinstance(self.quality, Quality) or not any(
                c.get("reports") and required(c, self.task) for c in self.cfg["quality"]["checks"]):
            return None
        if class_evidence.green_test_scope(self.task):
            additions, updates = self.green_test_additions(), self.test_updates()
            if any(path.endswith(".py") for path in additions) or any(item["path"].endswith(".py") for item in updates):
                return additions, updates
        elif self.task.get("verification") in {"red", "preserve"}:
            # A selected RED or an unchanged baseline alone cannot prove a new companion test ran.
            new = feature_evidence.new_python_tests(self.data["baseline"]["manifest"], self.tests_before_updates())
            if new:
                return new, ()

    def new_method_scope(self):
        manifest = self.data["baseline"]["manifest"]
        additions = self.green_test_additions()
        scope = green_requirements.new_method_scope(self.task, manifest, additions, needs_new_test_method)
        if not scope and self.task.get("verification") not in {"red", "preserve"}:
            return None
        if not isinstance(self.quality, Quality):
            return green_requirements.MethodProof(scope, None, [], {}) if scope else None
        if scope is None and not any(c.get("reports") and required(c, self.task)
                                     for c in self.cfg["quality"]["checks"]):
            return None
        rules = self.cfg["file_rules"]
        return green_requirements.method_proof(
            self.task, scope, manifest, writer_edits(self.data), self.cfg["quality"].get("red", {}),
            rules.test_name if rules.test_patterns else rules.writable_test)

    def check_feature_tests(self, records, evidence):
        if not all(r["passed"] for r in records):
            return
        module_red.verify_primary(self.cfg["quality"], self.task, self.data.get("red_tests"), records)
        manifest = self.data["baseline"]["manifest"]
        additions = self.green_test_additions()
        originals = feature_evidence.added_test_sources(self.root, manifest, additions)
        classes = self.required_test_classes(records=records, added_sources=originals)
        if classes:
            paths = {item.path for item in classes if item.path.endswith((".java", ".kt"))}
            sources = {path: (approved_text(self.root, manifest.get(path), path), text)
                       for path, text in additions.items() if path in paths}
            class_evidence.verify(evidence, classes, writer_edits(self.data), options=self.cfg["quality"], sources=sources)
        green_requirements.require_mapped_jvm_tests(
            self.cfg["quality"], self.task, manifest, writer_edits(self.data), originals, classes)
        if inputs := self.python_proof_inputs():
            python_proof = feature_evidence.verify_python_proof(evidence, self.root, manifest, *inputs,
                                                                written=self.tests_before_updates())
            if self.data.get("plan_files") and self.planned():
                green_requirements.require_planned_python_tests(self.declared_files(), manifest, inputs[0], python_proof)
        if proof := self.new_method_scope():
            proof.verify(records)

    def store_derived(self, found):
        owners = self.data.pop("derived", {})
        old = {path: (entry, self.data["edits"].pop(path)) for path, entry in owners.items()}
        if found:
            self.data["edits"].update({path: text for path, (_, text) in found.items()})
            self.data["derived"] = {path: entry for path, (entry, _) in found.items()}
        if old != found:
            for stale in ("verified_candidate", "exported_diff", "final_review", "security_final_review"):
                self.data.pop(stale, None)
            self.data["approvals"].pop("final", None)

    def require_build(self, quality, operation, *, entering_stage=False):
        """Check the permit for every build. Only a new local stage needs a live terminal."""
        if self.auto or quality.require_permit or quality.permit is not None:
            validate_permit(quality, self.root, self.cfg, self.task["id"], operation)
            if not entering_stage or not self.auto or quality.execution.isolated:
                return
            attended = self.build_terminal and self.build_terminal()
        else:
            attended = quality.attended
        require(attended, "Unattended candidate checks require enforced OS isolation; use an attended run")

    def _record_checks(self, records, evidence, candidate):
        """Record completed checks, independently of whether the run qualifies for replay."""
        for item in records:
            item.update(candidate=candidate, evidence=evidence.name, at=now())
            self.clean_build_output(item)
            self.data["gates"].append(item)
            if item["gate"].startswith("DIFF-"):
                continue
            progress.say(f"[CHECK] {self.check_line(item)} · {self.shown(evidence.name)}")
            if not item["passed"] and (first := first_failure(item)):
                progress.say(f"  first failure: {first}")

    @contextmanager
    def _inventory_check(self, records, evidence, fingerprint):
        """Keep the actual build result even when its test evidence falls short."""
        try:
            yield
        except Blocked as error:
            # Some checks name missing evidence by their diagnostic alone. What a writer may correct is decided later.
            if error.code != "missing_evidence" and not (
                    error.code is None and str(error).startswith("MISSING_EVIDENCE:")):
                raise
            # The command passed but the report comparison did not. Never checkpoint this run.
            failed = {"gate": "TEST INVENTORY", "passed": False}
            # Do not publish a partial inventory or an integration verdict before discovery passes.
            builds = [dict(record) for record in records if record["gate"] != coverage.INTEGRATION_GATE]
            for build in builds:
                build.pop("baseline_inventory", None)
            self._record_checks([*builds, failed], evidence, fingerprint())
            self.state.save()
            kind = class_evidence.MissingTestMethod if isinstance(error, class_evidence.MissingTestMethod) else Blocked
            raise kind(f"{error}. Evidence: {self.shown(evidence.name)}", code="missing_evidence") from error

    def green_with_inventory(self, candidate, directory, evidence, runtime, *, fingerprint, moves=None):
        """A new candidate always earns GREEN. Only the unchanged source inventory can travel between runs."""
        options = self.cfg["quality"]
        checks = [item for item in options["checks"] if required(item, self.task)]
        if not isinstance(self.quality, Quality) or not any(check.get("reports") for check in checks):
            return candidate()

        # A custom runner may supply results without reporting inventories. Never start a real build
        # on its behalf unless it supplied a passing test inventory to compare.
        records = None
        if type(self.quality).green is not Quality.green:
            records = candidate()
            if not self.quality.inventories or not all(r["passed"] for r in records):
                return records

        base = self.data["baseline"]
        cache = self.root / self.cfg["verrun"]["local_directory"] / "cache/baseline"
        key = baseline_cache.key(base, options, runtime, baseline_cache.policy_digest(self.root, self.cfg), checks)
        destination = directory / "baseline-inventory"
        known = baseline_cache.restore(cache, key, destination)
        if known is not None:
            if records is None:
                records = candidate()
            if not run_decisions.needs_inventory(records, self.quality.inventories):
                return records
            self.data.setdefault("reused", []).append("check:baseline-inventory")
            progress.say("[VERRUN] Reused verified baseline test inventory")
        else:
            work = directory / "inventory-baseline"
            self.make_snapshot(work)
            names = set(base["manifest"])
            quality = TreeQuality(self.cfg, self.quality.cache, names, read_manifest(work, names)[1],
                                  subrun=self.quality.subrun())
            self.require_build(quality, "baseline")
            destination.mkdir()

            def baseline():
                # No candidate edits, derived commands or accepted RED obligations.
                results = quality.green(self.task, work, destination, work, {})
                quality.compare(work)
                require(not quality.changed and not quality.written, "Baseline inventory check changed source files")
                return results

            if records is None:
                records, results = parallel_green(candidate, self.quality, baseline, quality)
                if results is None:
                    return records
            else:
                results = baseline()
            known = quality.inventories
            run_evidence.require_baseline(results, known, integration=self.quality.integration_patterns is not None,
                                          allow_skipped=skips.allowed(self.cfg) and not self.preserve_route())
            # The count-only cache cannot establish which invocations were skipped.
            if not any(row.get("skipped") for row in results):
                baseline_cache.store(cache, key, destination, known)
        shutil.move(destination, evidence / "baseline-inventory")
        if integration_failure.needs_compile_baseline(records):
            # No candidate tests ran. Never present the original reports as a passed comparison.
            next(r for r in records if not r["passed"])["compile_baseline"] = "baseline-inventory"
            return records
        failing = next((r for r in records if r.get("test_failure")), None)
        if failing:
            if integration_failure.explained_by_candidate(self.task, failing, known, self.quality.cases):
                failing["tests_baseline"] = "baseline-inventory"
            if failing["test_failure"] == integration_failure.UNIT_FAILURE:
                # A failed unit check may never reach later reports. It cannot prove a full inventory.
                return records
        with self._inventory_check(records, evidence, fingerprint):
            reduced = (self.quality.compare_baseline_inventory(known, test_moves=moves) if moves
                       else self.quality.compare_baseline_inventory(known))
        records[-1]["baseline_inventory"] = {
            "evidence": "baseline-inventory",
            "reduced": reduced,
            **({"moves": json_sha(moves)} if moves else {}),
        }
        with self._inventory_check(records, evidence, fingerprint):
            classes = self.required_test_classes(records=records)
            if all(record["passed"] for record in records):
                module_red.record_primary(options, self.task, self.data.get("red_tests"), self.quality.cases,
                                          records[-1]["baseline_inventory"])
                if inputs := self.python_proof_inputs():
                    sources, updates = inputs
                    feature_evidence.check_python_methods(self.root, base["manifest"], sources, known,
                                                          self.quality.inventories, updates, evidence=evidence)
                if proof := self.new_method_scope():
                    proof.record(records[-1]["baseline_inventory"], known, self.quality.inventories,
                                 classes, new_test_method_files)
        if classes:
            # Only destinations of the moves just reconciled above can count in a new report group.
            from .evidence.inventory import validate_test_moves
            verified = validate_test_moves(moves) if moves else ()
            transferred = {location for _, targets in verified for location in targets}
            class_evidence.record(evidence, classes, known, self.quality.inventories, transferred=transferred)
            records[-1]["baseline_inventory"]["required_classes"] = len(classes)
        if self.preserve_route():
            require(known and all(known.values()) and known.keys() == self.quality.inventories.keys(),
                    "Preserve requires a complete baseline test inventory for every report group")
            # Bind every extra invocation to the logical method and its report group without saving raw names.
            records[-1]["baseline_inventory"]["added"] = {
                json_sha([group, test.module, test.owner, test.method]): count
                for group, inventory in self.quality.inventories.items()
                for test, count in (inventory - known[group]).items()
            }
        return records

    def needs_characterisation(self):
        return bool(set(self.task["test_files"]) - self.moved_test_paths())

    def characterisation_edits(self):
        tests = set(self.task["test_files"]) - self.moved_test_paths()
        edits = {name: text for name, text in writer_edits(self.data).items() if name in tests}
        if suite := self.task.get("red_suite"):
            require(red_file(tests, suite, self.task["red_selector_kind"]) in edits,
                    "No test was added in the approved characterisation suite")
        return edits

    def characterisation_view(self):
        """Restrict both build and replay to the tests runnable against original modules."""
        from copy import copy
        view = copy(self)
        edits = self.characterisation_edits()
        view.task = {**self.task, "test_files": list(edits)}
        view.data = {**self.data, "refinement": {**self.data["refinement"], "test_moves": []}, "edits": edits}
        return view

    def characterisation_hash(self):
        return json_sha({"baseline": self.data["baseline"]["fingerprint"], "edits": self.characterisation_edits()})

    def negative_red_edits(self, edits):
        """Replay RED with all test additions, omitting only the approved changes made after RED."""
        tests = {path: text for path, text in edits.items() if path in self.task["test_files"]}
        if not self.test_updates(before_red=False):
            return tests
        # A later expectation can legitimately fail on the original code. First require that GREEN
        # ran exactly the locked RED tests plus the approved updates, including every writer addition.
        require(self.data.get("red_test_text") and self.updates_made() == "all",
                "Negative RED requires locked tests and all approved test updates")
        self.require_red_tests()
        original = self.tests_before_updates()
        expected = {**original, **{path: self.with_updates(path, original.get(path)) for path in self.updated_paths()}}
        require(tests == expected, "Negative RED found an unapproved difference in the GREEN tests")
        return self.tests_in_red()

    def focused_green(self, work, directory, evidence):
        permit = self.quality.permit
        rule = self.cfg["quality"].get("red") or {}
        if (permit is None or not {"red", "check"} <= permit.allowed_operations
                or not self.data["approvals"].get("baseline") or not self.has_approval("baseline")):
            return None
        selected = targeted_green.selected_file(self.task, rule)
        if not selected or not safe_path(work, selected).is_file():
            return None
        # This is a candidate check that runs the RED command, so it needs both permissions.
        quality = self.quality.subrun()
        self.require_build(quality, "red")
        self.require_build(quality, "check")
        focused = directory / "targeted"
        folders = self.cfg["quality"]["build_directories"]
        names = set(self.data["baseline"]["manifest"]) | set(self.data["edits"])
        shutil.copytree(work, focused, symlinks=True, ignore=ignore_build_outputs(work, folders))
        before = read_manifest(focused, names)[1]
        task = {**self.task, "red_tests": self.data.get("red_tests"),
                "red_file_new": red_file_new(self.task, self.data["baseline"]["manifest"])}
        failure = targeted_green.failure(quality, task, focused, evidence / targeted_green.EVIDENCE)
        changed, written = tree_changes(focused, names, before, folders)
        require(not changed, "Focused GREEN command changed candidate files")
        require(not written, "Focused GREEN command wrote files outside build outputs")
        return failure

    def focused_updates_approved(self, failure):
        """Only complete failures in existing tests with the owner's exact edits may be disputed."""
        updates = self.task.get("test_updates") or []
        if updates != ((self.data.get("refinement") or {}).get("test_updates") or []):
            return False
        if not updates:
            return True
        failing = self.failed_tests([failure])
        return (self.data["approvals"].get("baseline", {}).get("actor") == OWNER
                and self.has_approval("baseline") and not failure["errors"]
                and len(failing) == failure["failures"] and self.in_updated_tests(failing))

    def can_correct_focused(self, failure):
        """One ordinary implementation correction across risk levels when covered by the automatic budget."""
        if not (self.auto and self.call_limit is not None and self.data.get("model_calls")
                and failure["gate"] == targeted_green.GATE and "red_passed" in failure
                and not failure.get("environment_failure") and self.red_route()
                and self.data["corrections"] == 0 and self.focused_updates_approved(failure)
                and self.cfg["verrun"]["max_correction_iterations"] > 0
                and self.calls_made() + 1 + self.final_reviews() <= self.call_limit):
            return False
        _, extra = self.beyond_approved([self.call("correct", self.implementation_role())])
        if extra and not bool(self.extra_allowed and self.extra_allowed(len(extra))):
            return False
        reason = (f"{failure['gate']} reported {failure['failures']} failures and "
                  f"{failure['errors']} errors in the approved RED selection on the candidate.")
        stop = Stop("BLOCKED", resume_stage="GREEN_VERIFICATION", reason=reason, task_id=self.task["id"])
        return self.allow_auto_continuation(stop, key="targeted_green", calls_needed=1 + self.final_reviews())

    def handle_focused_failure(self, records, failure):
        if self.can_correct_focused(failure):
            # A dispute about a changed expectation goes back to its owner, never the test writer.
            failing = self.failed_tests([failure]) if self.task.get("test_updates") else None
            self.correction(self.green_evidence(records), failed=records, failing=failing)
            progress.say(f"[CHECK] {failure['gate']} · {failure['red_passed']}/{len(self.data['red_tests'])} "
                         "original RED tests passed · correcting implementation before full GREEN")
            return
        evidence = self.shown(failure["evidence"] + "/" + failure["targeted_evidence"])
        resume = f"{cli()} resume {self.task['id']}"
        if failure.get("environment_failure"):
            resume += " --auto" if self.auto else ""
            reason = f"Build environment or dependency resolution is blocked at {failure['gate']}."
            raise Blocked(f"{reason} Review the evidence and run {resume} to rerun verification "
                          f"after resolving the failure. No model retry was made. Evidence: {evidence}",
                          code="environment_failure")
        reason = (f"{failure['gate']} reported {failure['failures']} failures and "
                  f"{failure['errors']} errors in the approved RED selection on the candidate.")
        raise Blocked(f"{reason} Review the evidence and run {resume} without --auto at a terminal to allow "
                      f"full checks and corrections within the limit. No model retry was made. Evidence: {evidence}")

    def _derive_for_green(self, tree, evidence, original, edits, migration, integration):
        """Only validated derived files become part of the candidate and its checkpoint key."""
        work, options = tree.work, self.cfg["quality"]
        try:
            require(edits, "No writer changes to build a candidate from")
            for path in sorted(edits):
                owner = derived_owner(self.cfg, path)
                require(owner is None, f"{path} is written by derived {owner}; change its sources")
            manifest = self.data["baseline"]["manifest"]
            ran, found, left = self.quality.derive(work, evidence, original, manifest)
            generated = {path: text for path, (_, text) in found.items()}
            migration_evidence.require_registered_sql(self.root, options, manifest, edits=generated)
            require(not migrations.registered_scope(self.root, options, manifest, edits=generated),
                    "Registered migrations must be writer changes")
            require(self.integration_coverage({**edits, **generated}, migration=migration) == integration,
                    "Derived changes to integration coverage require explicit configuration")
            for path, (_, text) in found.items():
                # Store an independent file with the same mode that a commit would have.
                atomic_write(safe_path(work, path), text.encode(), mode=snapshot_mode(manifest, path))
            extra = set(found) | left
            openapi.verify(work, self.cfg, tree.names | extra, set(edits) | set(found))
            tree.include_generated(extra)
        except (VerrunError, OSError):
            self.store_derived({})
            self.state.save()
            raise
        self.store_derived(found)
        return ran, found

    def _run_red(self, quality, work, evidence, edits, *, accepted=None, runtime=None):
        from .technologies._jvm_workspace import companion_selector
        manifest = self.data["baseline"]["manifest"]
        task = {**self.task, "red_file_new": red_file_new(self.task, manifest)}
        records = quality.red(task, work, evidence)
        options = self.cfg["quality"]
        companions = companion_selector(options)
        for record in records:
            if problem := red_setup_problem(work, manifest, options, record):
                record.update(environment_failure=True, red_setup_problem=problem)
            if companions and record.get("passed"):
                single_red.selected_cases(task, options["red"], record, quality.cases.get("red-xml", []))
        if len(records) != 1 or not (identity := records[0].pop("single_assertion", None)):
            return records

        updates = self.test_updates(before_red=True)
        if (len(updates) != 1 or len(self.test_updates()) != 1 or task["red_file_new"]
                or self.data["approvals"].get("baseline", {}).get("actor") != OWNER
                or not self.has_approval("baseline")):
            return records
        path = updates[0]["path"]
        source = approved_text(self.root, manifest.get(path), path)
        if (path != red_file(task["test_files"], task["red_suite"], task.get("red_selector_kind", "legacy"))
                or not source or task["red_marker"] in source
                or edits != {path: self.with_updates(path, source, True)}):
            return records

        if accepted is None:
            original = work.parent / "original-test"
            self.make_snapshot(original)
            tree = build_workspace.CandidateTree(original, manifest, self.cfg["quality"]["build_directories"])
            control = quality.subrun()
            self.require_build(control, "red")
            output = evidence / "original-test"
            output.mkdir()
            before = control.red(task, original, output)
            tree.verify()
            cases = control.cases.get("red-xml", [])
            if companions and len(before) == 1:
                cases = single_red.selected_cases(task, options["red"], before[0], cases)
            require(single_red.original_passed(identity, before, cases),
                    "RED requires the same single test to pass on the unchanged source before the approved update")
            records[0]["original_test"] = {"identity": identity, "evidence": output.name}
        else:
            # Negative RED replays the locked test on the original production code after full GREEN.
            self.require_red_tests()
            require(self.data.get("red_test_text") and accepted == [identity],
                    "Negative RED did not reproduce the locked single test")
            fingerprint = json_sha({"baseline": self.data["baseline"]["fingerprint"], "edits": edits})
            key = checkpoints.key("red", self.data["baseline"]["commit"], fingerprint, self.cfg["quality"],
                                  runtime, self.data["policy_hash"])
            proof = self.data.get("quality_checkpoints", {}).get(key)
            prior = self.checked_quality_records(proof, stage="red", candidate=fingerprint)
            require(single_red.proved(identity, prior),
                    "Negative RED lost a passing test or lacks the verified original test")
        records[0].update(passed=True, red_tests=[identity])
        return records

    def _negative_red(self, directory, evidence, edits, accepted, runtime):
        manifest = self.data["baseline"]["manifest"]
        tests = self.negative_red_edits(edits)
        with build_workspace.negative_copy(
                directory, evidence, manifest, tests,
                self.cfg["quality"]["build_directories"], self.make_snapshot) as (work, output):
            quality = self.quality.subrun()
            self.require_build(quality, "red")
            records = self._run_red(quality, work, output, tests, accepted=accepted, runtime=runtime)
            return run_evidence.negative_red_record(accepted, records)

    def quality_run(self, stage, suite=None, suite_source=None, *, characterisation=False):
        engine = isinstance(self.quality, Quality)
        options = self.cfg["quality"]
        detail = self.data.get("refinement") or {}
        moves = detail.get("test_moves")
        if moves and characterisation:
            self.data.setdefault("quality_checkpoints", {})
            # The filtered copy must publish the first reuse to the same history as later ones.
            self.data.setdefault("reused", [])
            return self.characterisation_view().quality_run(stage, suite, suite_source, characterisation=True)
        green = stage == "green" and not characterisation
        if green and detail.get("delete_files"):
            self.require_approved_test_lines()
            self.moved_test_paths()
        edits = self.characterisation_edits() if characterisation else writer_edits(self.data)
        if engine:
            self.require_build(self.quality, "probe", entering_stage=True)
        migration = self.migration_gate(edits, ask=True) if green else any(
            migrations.under(path, layout["locations"]) for layout in options.get("migrations", [])
            for path in self.task.get("implementation_files", []))
        integration = self.integration_coverage(edits, migration=migration)
        checks = [check for check in options["checks"] if required(check, self.task)]
        if integration and green:
            require(not (problem := integration.setup_problem(checks)), f"CONFIGURATION_REQUIRED: {problem}",
                    code="configuration_required")
            require(engine, "MISSING_EVIDENCE: integration requires engine-collected reports",
                    code="missing_evidence")
        if engine:
            self.quality.integration_patterns = set(integration.required.values()) if integration else None
            self.quality.integration_sources = run_decisions.compile_sources(
                self.task.get("implementation_files", ()), edits, self.data["baseline"]["manifest"],
                green=green, integration=integration, check_count=len(checks))
        runtime_identity = self.quality.runtime_identity(self.root) if engine else None
        policy = self.data["policy_hash"]
        # The tests accepted in RED are part of what GREEN must show, so they are part of what it can be reused for.
        accepted = self.data.get("red_tests") if stage != "red" and self.red_route() else None
        fingerprint = self.characterisation_hash if characterisation else self.candidate_hash
        if characterisation:
            require(stage == "green" and self.preserve_route() and self.characterisation_edits(),
                    "Characterisation requires additive tests on a preserve task")
            suite = "characterisation"

        def checkpoint_key():
            return checkpoints.key(stage, self.data["baseline"]["commit"], fingerprint(), options,
                                   runtime_identity, policy, accepted=accepted, suite=suite)

        key = checkpoint_key()
        verified = self.data.get("quality_checkpoints", {}).get(key)
        if run_decisions.may_replay(verified, stage, policy, engine=engine, runtime=runtime_identity):
            records = self.checked_quality_records(verified, stage=stage, candidate=fingerprint(), refresh_legacy=True)
            if records and (not (integration and green) or any(r["gate"] == coverage.INTEGRATION_GATE for r in records)):
                label = "characterisation" if characterisation else stage
                self.data.setdefault("reused", []).append("check:" + label)
                progress.say(f"[VERRUN] Reused {label.upper()} evidence for identical candidate")
                return records
        focused_stop = None
        with tempfile.TemporaryDirectory(prefix=f"{stage}-workspace-") as temporary:
            directory = Path(temporary).resolve()
            work, original = directory / "candidate", directory / "baseline"
            # What the writers wrote. A derived file is made by the GREEN build and never kept for RED.
            self.make_snapshot(work, edits)
            evidence = Path(tempfile.mkdtemp(prefix=f"{stage}-evidence-", dir=self.state.directory))
            source_names = set(self.data["baseline"]["manifest"]) | set(edits)
            source_names.difference_update(deleted_files(self.data) & edits.keys())
            folders = options["build_directories"]
            tree = build_workspace.CandidateTree(work, source_names, folders)

            if stage == TESTS_FIRST_STAGE:
                task = {**self.task, "red_suite": suite, "red_file_new": True}
                try:
                    records = [tests_first_record(item, suite, suite_source)
                               for item in self.quality.red(task, work, evidence)]
                except Blocked as error:
                    records = [tests_first_skipped(f"the command could not run: {error}", suite, suite_source)]
            elif stage == "red":
                records = self._run_red(self.quality, work, evidence, edits)
            else:
                for path in edits:
                    openapi.allow_edit(self.cfg, path, tests=path in self.task.get("test_files", ()))
                generating = options.get("derived") and not characterisation
                if not generating:
                    openapi.verify(work, self.cfg, source_names, edits)
                self.make_snapshot(original)
                # Fail before any generator, dependency install or cold inventory build. Generated
                # paths get their own checks after generation and cannot replace writer evidence.
                native = getattr(self.quality.green, "__func__", None) is BUILTIN_GREEN
                diff_names = sorted(edits)
                writer = self.quality.diff_checks(work, evidence, original, edits) if native else []
                made = (writer,) if native else ()
                if not all(item["passed"] for item in writer):
                    if not characterisation:
                        self.store_derived({})
                elif generating:
                    ran, found = self._derive_for_green(tree, evidence, original, edits, migration, integration)
                    key = checkpoint_key()
                    if native:
                        generated = self.quality.diff_checks(work, evidence, original, found, start=len(writer) + 1)
                        diff_names.extend(sorted(found))
                        made = ([*ran, *writer, *generated],)
                    else:
                        made = (ran,)
                def candidate():
                    task = {**self.task, "red_tests": accepted} if accepted else self.task
                    contents = edits if characterisation else self.data["edits"]
                    results = self.quality.green(task, work, evidence, original, {} if native else contents, *made)
                    if green and integration and native:
                        integration_failure.mark_test_failure(
                            task, options, integration, checks, results, self.quality.cases, evidence)
                    tree.verify()
                    return results

                if made and not all(r["passed"] for r in made[0]):
                    records = candidate()
                else:
                    if native and not characterisation and accepted and self.quality.permit:
                        focused_stop = self.focused_green(work, directory, evidence)
                        tree.verify()
                    records = ([*made[0], focused_stop] if focused_stop
                               else self.green_with_inventory(candidate, directory, evidence, runtime_identity,
                                                              fingerprint=fingerprint, moves=moves))
            if characterisation:
                require(not any(r.get("integration_status") == "ENVIRONMENT_FAILURE" for r in records),
                        "ENVIRONMENT_FAILURE: Docker or Testcontainers is unavailable; inspect local evidence",
                        code="environment_failure")
            # A failed focused precheck stops before the integration build can run.
            if integration and green and not focused_stop:
                records.append(run_evidence.integration_record(
                    integration, checks, records, evidence, task=self.task, options=options,
                    accepted=accepted, cases=self.quality.cases))
            if green or characterisation:
                with self._inventory_check(records, evidence, fingerprint):
                    self.check_feature_tests(records, evidence)
            if stage in {TESTS_FIRST_STAGE, "red"}:
                tree.verify()
            if run_decisions.needs_negative_red(stage, accepted, records, engine=engine):
                records[-1]["negative_red"] = self._negative_red(directory, evidence, edits, accepted, runtime_identity)
        whitespace = [item for item in records if item["gate"].startswith("DIFF-")]
        if whitespace:
            contents_for_display = edits if characterisation else self.data["edits"]
            progress.say(f"[CHECK] {whitespace_line(whitespace, diff_names if native else sorted(contents_for_display))} · "
                         f"{self.shown(evidence.name)}")
        self._record_checks(records, evidence, fingerprint())
        # Save unavailable optional checks for the live review only. They never qualify for replay.
        checkpoint = {"policy_hash": policy, "baseline_commit": self.data["baseline"]["commit"], "records": records}
        if run_decisions.keep_for_review(records, stage, engine=engine):
            checkpoint["evidence"] = checkpoints.evidence_manifest(self.state.directory, evidence)
            self.data.setdefault("quality_checkpoints", {})[key] = checkpoint
        self.state.save()
        return records

    @staticmethod
    def preserved_inventory(records):
        require(checkpoints.reusable({"records": records}, "green") and
                all(not r.get(key) for r in records for key in ("failures", "errors", "skipped")) and
                any(type(r.get("tests")) is int and r["tests"] > 0 for r in records),
                "Preserve requires passing GREEN reports with no failures, errors or skipped tests")
        return green_requirements.preserved_additions(records)

    def require_preserved_tests(self, records, before):
        actual = self.preserved_inventory(records)
        if moves := (self.data.get("refinement") or {}).get("test_moves"):
            require(any(row.get("baseline_inventory", {}).get("moves") == json_sha(moves) for row in records),
                    "GREEN requires verified evidence for every approved test move")
        if self.test_route() and self.needs_characterisation():
            expected = self.preserved_inventory(before)
            require(expected and all(actual.get(test, 0) >= count for test, count in expected.items()),
                    "GREEN must run every characterisation test that passed on the original production code")

    def tests_first_skip(self, reason):
        """Records that the new tests were not run before implementation, and why."""
        record = {**tests_first_skipped(reason), "candidate": self.candidate_hash(), "at": now()}
        if not any(item.get("gate") == TESTS_FIRST and item.get("candidate") == record["candidate"]
                   and item.get("reason") == reason for item in self.data["gates"]):
            self.data["gates"].append(record)
            progress.say(f"[CHECK] {self.check_line(record)}")
        self.data.pop("tests_first_stale", None)
        self.state.save()

    def tests_first_suite(self):
        """The suite the [quality.red] command runs for the new tests, and where it comes from; (None, None) when
        the task names none: the suite of the task, else the one test file read from the candidate."""
        if self.task.get("red_suite"):
            return self.task["red_suite"], "task"
        files = self.task.get("test_files") or []
        if len(files) != 1:
            return None, None
        path = files[0]
        try:
            file = safe_path(self.root, path)
            edited = self.data["edits"].get(path)
            if edited is None and not file.is_file():
                return None, None
            if SELECTOR_KINDS[self.task.get("red_selector_kind", "legacy")].is_path:
                return path, "file"
            text = file.read_text() if edited is None else edited
            return declared_suite_name(file.stem, text) or file.stem, "file"
        except (OSError, UnicodeError, VerrunError):
            return None, None

    def tests_before_implementation(self):
        """Runs the [quality.red] command once on the candidate with only the test changes and saves the result as
        a gate of its own. It is a fact for the writers and the reviewer, not RED evidence, and it never stops the
        task: only the integrity checks of quality_run can."""
        if not (self.cfg["quality"].get("red") or {}).get("argv"):
            return self.tests_first_skip("the project has no [quality.red]")
        if not isinstance(self.quality, Quality):
            return None
        suite, source = self.tests_first_suite()
        if suite:
            try:
                red_file(self.task["test_files"], suite, self.task.get("red_selector_kind", "legacy"))
            except VerrunError:
                suite = None
        if not suite:
            return self.tests_first_skip("the task names no suite that [quality.red] can run")
        progress.say("[CHECK] New tests before implementation: the [quality.red] command runs on the tests-only "
                     "candidate. This is not RED evidence, and a failure does not stop the task")
        for record in self.quality_run(TESTS_FIRST_STAGE, suite, source):
            if record not in self.data["gates"]:
                self.data["gates"].append(record)
            require(record.get("integration_status") != "ENVIRONMENT_FAILURE",
                    "ENVIRONMENT_FAILURE: Docker or Testcontainers is unavailable; inspect local evidence",
                    code="environment_failure")
        self.data.pop("tests_first_stale", None)
        self.state.save()
        return None

    def tests_first_fact(self):
        """The latest run of the new tests before implementation as one line, or None when there is none or the
        tests were corrected since."""
        if self.data.get("tests_first_stale"):
            return None
        gate = next((item for item in reversed(self.data["gates"]) if item.get("gate") == TESTS_FIRST), None)
        return tests_first_fact_text(gate) if gate else None
