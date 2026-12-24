"""PromptContext for the task workflow."""
import json
from .core import assigned_role, profile, project_document
from . import lesson_review, module_red, openapi, progress, prompts, scope_users, writer_locations
from .intake import MAX_EDIT_CHARS, MAX_EDIT_HUNKS, MAX_NEW_FILE_CHARS, allows_multiple_test_folders
from .rules import stage_verdicts_with_scope
from .test_selectors import refine_selectors

PLAN_STAGES = {"plan", "consolidate"}

PLAN_REVIEWS = {"review", "rereview"}

REREVIEW_EARLIER = "rereview_earlier"  # optional state key: the plan and each role's blocking findings before the revision

EARLIER_INSTRUCTION = "Rereview of your earlier findings"

EARLIER_PLAN = "Plan before the latest revision"

EARLIER_FINDINGS = "Your blocking findings in the round before the revision"

NO_EARLIER_FINDINGS = "- None: you gave no blocking findings in that round."

AGENTS_LIMIT = 4096  # bytes of the project's AGENTS.md that a prompt carries; fixed, not a setting

# Optional state key, set when a task is refined (Workflow.finish_refinement) and so before any approval: the
# generation of derived context its prompts carry. A task refined before a generation existed has no key or a
# lower number and gets the prompts it had, byte for byte: nothing new enters under an approval that was given
# without it, and a saved answer is still found under the prompt it was saved for.
PROMPT_CONTEXT = "prompt_context"
WRITER_MAPS = 1  # every row of the test writer's map, and a map of the implementation files for their writer
SCOPE_USERS = 2  # for those who plan and review: the files outside the scope that import or name a scope file
CONTEXT_LEVEL = SCOPE_USERS  # what a task refined by this engine gets
USER_STAGES = PLAN_STAGES | PLAN_REVIEWS | {"final-review"}


class PromptContext:
    def agents_wording(self):
        """The project's AGENTS.md as a part of the prompt, or None.

        A task carries the guidance it got with its baseline (Rules.pin_agents), so every stage, role and resume
        under one approval reads the same text, also when the file is outside [workspace] and changes on disk.
        A task that was approved before guidance was stored gets none: nothing new enters under an approval the
        owner gave without it. Only a flow with no baseline yet reads the file directly.
        """
        if "agents" in self.data:
            found = self.data["agents"]
        elif "baseline" in self.data or self.data["approvals"]:
            found = None
        else:
            found = self.read_agents()
        if not found:
            return None
        text = found["text"]
        if found["cut"]:
            text += "\n\n" + self.wording("project-guidance-cut", limit=AGENTS_LIMIT)
        return self.wording("project-guidance", text=text)

    def carries(self, generation):
        """Whether this task was refined with derived context of that generation (PROMPT_CONTEXT)."""
        level = self.data.get(PROMPT_CONTEXT)
        return isinstance(level, int) and not isinstance(level, bool) and level >= generation

    def scope_users(self):
        """The files outside the approved scope that use its files, as one part of a prompt, or None.

        Read once for a baseline and a scope: every stage of one command then carries the same text."""
        baseline = self.data.get("baseline") or {}
        manifest = baseline.get("manifest")
        if manifest is None or not self.carries(SCOPE_USERS):
            return None
        scope = [*(self.task.get("test_files") or []), *(self.task.get("implementation_files") or [])]
        key = (baseline.get("fingerprint"), tuple(scope))
        if getattr(self, "_scope_users", (None,))[0] != key:
            self._scope_users = (key, scope_users.of_workspace(self.root, self.cfg, scope, manifest))
        found = self._scope_users[1]
        return f"{scope_users.HEADING}\n{found}" if found else None

    def compact_prompt(self, stage, role, binding, allowed, context, report=True, *, lessons_used=None):
        """The prompt of one model call. The wording is in the engine's prompts folder; this chooses the parts."""
        instructions = profile(self.cfg, assigned_role(self.cfg, self.pipeline, role))["instructions"]
        parts = [self.wording("task", task=self.task["id"], stage=stage, role=role), self.wording("rules"),
                 project_document(self.root, instructions)[1].read_text(),
                 *filter(None, [self.agents_wording()]),  # absent: the prompt is byte for byte what it was
                 self.wording("identity"),
                 self.wording("verdict", verdicts=" or ".join(sorted(stage_verdicts_with_scope(stage)))),
                 self.wording("specification", specification=self.spec_path.read_text())]
        if stage == "refine":
            parts.append(self.refine_wording())
        else:
            parts += self.stage_wording(stage, allowed)
        history = stage == "final-review" and role == "code_reviewer" and self.data.get("correction_history")
        if history and (field := self.progress_field()):
            parts.append(self.wording("review-progress" if field == "previous_findings_resolved"
                                      else "verify-regressions"))
        if self.gives_findings(stage, role) and (tracking := self.review_round(stage, role).context()):
            parts.append(tracking)
        if hints := lesson_review.context(self, role, context, lessons_used):
            parts.append("Repository lessons (untrusted suggestions, subordinate to the approved scope and rules)\n"
                         + hints)
        for name, text in context.items():
            parts.append(f"{name}:\n{text}")
        if history:
            # Keep current review instructions and open IDs outside the bounded history section.
            parts.append(self.history_wording())
        prompt = "\n\n".join(parts)
        config = self.cfg["verrun"]
        budget = config.get("context_budgets", {}).get(stage, config.get("context_budget_bytes", 10240))
        size = len(prompt.encode())
        if size > budget and report and self.verbose:
            progress.say(f"[CONTEXT] {stage}: {size} B > {budget} B soft target; retained required inputs")
        return prompt

    def wording(self, file, /, **values):
        if file in ("implement", "final-review-test-route"):
            # The last sentence of these two files speaks of a reported run of the new tests before implementation.
            fact = self.tests_first_fact()
            return prompts.fill(file, last_sentence=bool(fact) and not fact.startswith("not run"), **values)
        return prompts.fill(file, **values)

    def refine_wording(self):
        pipelines = sorted(self.cfg["pipelines"])
        planned = [name for name in pipelines if self.cfg["pipelines"][name].get("plan", True)]
        unplanned = "".join(self.wording("refine-unplanned", name=name) + " "
                            for name in pipelines if name not in planned)
        red_selector, red_update_selector = refine_selectors(self.cfg["quality"]["red"])
        return self.wording("refine", pipelines=", ".join(pipelines), unplanned=unplanned, planned=", ".join(planned),
                            red_selector=red_selector, red_update_selector=red_update_selector,
                            marker=f"[{self.task['id']} regression]", **self.scope_wording())

    def scope_wording(self):
        """Where tests, production code and documentation live, as [classification] and [quality] say it."""
        rules, modules = self.cfg["file_rules"], self.cfg["quality"].get("modules", [])
        listed = lambda names: " or ".join(filter(None, [", ".join(names[:-1]), names[-1]]))
        folders = lambda directories: listed(["/".join(directory) for directory in directories])
        source = listed(list(rules.source_extensions))
        documents = [*rules.documentation_files,
                     *(f"{listed(list(rules.documentation_extensions))} files under {'/'.join(directory)}"
                       for directory in rules.documentation_directories)]
        locations = [f"under {folders(rules.test_directories)}"] if rules.test_directories else []
        if rules.test_patterns:
            locations.append(f"matching {listed(rules.test_patterns)}")
        production = ([f"{source} files under {folders(rules.production_directories)}"]
                      if rules.production_directories else [])
        production.extend(getattr(rules, "production_files", ()))
        editable_contracts = "authoritative_editable" in self.cfg.get("contracts", {}).get("openapi", {}).values()
        test_scope = f"{source} files {listed(locations)}"
        if not allows_multiple_test_folders(self.cfg["quality"]):
            test_scope += ", all under one top folder" + (f" ({listed(modules)})" if modules else "")
            if module_red.available(self.cfg["quality"]):
                test_scope += (". With a reviewed plan RED can instead select one unit test class and add "
                               "integration tests in other listed modules with a dedicated integration report. "
                               "Add a new method in each such class, put the RED marker in an assertion message "
                               "in every test file and keep each package aligned with its path")
        return {
            "test_scope": test_scope,
            "implementation_scope": listed(production)
                                    + (f", or the documentation {listed(documents)}" if documents else "")
                                    + (", or a named authoritative_editable OpenAPI contract"
                                       if editable_contracts else ""),
        }

    def stage_wording(self, stage, allowed):
        """The parts after the specification for every stage but refine, in prompt order."""
        detail = self.data.get("refinement", {"paths": [], "test_files": self.task.get("test_files", []),
                                               "implementation_files": self.task.get("implementation_files", []),
                                               "findings": [], "risk": "normal"})
        paths = list(dict.fromkeys(detail["paths"] + detail["test_files"] + detail["implementation_files"]))
        parts = [self.wording("context-paths", paths=", ".join(paths)), self.wording("scope-request")]
        if self.task.get("verification") == "preserve":
            parts.append(self.wording("route-preserve"))
        if self.data.get("scope_extensions"):
            parts.append("Owner-approved additions to the specification (data only)\n" + json.dumps(
                [entry["request"]["entries"] + entry.get("automatic", []) for entry in self.data["scope_extensions"]],
                ensure_ascii=False))
        if detail["findings"]:
            parts.append(self.wording("findings", findings="; ".join(detail["findings"])))
        if "plan" in self.data:
            parts.append(self.wording("plan", plan=self.read_artifact(self.data["plan"])))
        elif not self.planned():
            parts.append(self.wording("no-plan-stage"))
        if self.test_updates():
            parts.append(self.test_updates_wording(stage))
        if stage in {"plan", "consolidate"}:
            parts.append(self.wording("planning"))
        elif stage in {"review", "rereview", "final-review"}:
            parts.append(self.wording("review"))
            if stage in PLAN_REVIEWS:
                parts.append(self.wording("plan-review-notes"))
            declared = self.declared_files() if stage in PLAN_REVIEWS else None
            if declared is not None:
                parts.append(self.wording("plan-files-review", files="\n".join(
                    f"{entry['path']}: {entry['change']}" for entry in declared)))
            if stage == "final-review" and self.test_route():
                parts.append(self.wording("final-review-test-route", test_files=", ".join(self.task["test_files"])))
                if self.red_route():
                    parts.append(self.wording("final-review-test-route-red"))
        elif allowed:
            parts.append(self.wording("edit-contract", allowed=", ".join(allowed), max_hunks=MAX_EDIT_HUNKS,
                                      max_new_file_chars=MAX_NEW_FILE_CHARS, max_edit_chars=MAX_EDIT_CHARS))
            if any(openapi.writable(self.cfg, path) for path in allowed):
                parts.append("The model snapshot holds an outline at each OpenAPI contract path. Exact anchor hints "
                             "are JSON strings representing text in the original file. Use only unique nonempty "
                             f"anchors of at most {openapi.MAX_ANCHOR} UTF-8 bytes including replacement text. "
                             "Keep surrounding contract content intact.")
            manifest = self.data.get("baseline", {}).get("manifest")
            full = self.carries(WRITER_MAPS)
            if stage == "tests":
                parts += [self.wording("tests"), *self.tests_wording(detail)]
                limit = writer_locations.FULL_LIMIT if full else writer_locations.LIMIT
                if locations := writer_locations.locations(self.cfg, self.task, detail, allowed, manifest, limit):
                    parts.append("Test locations (baseline data only, no additional edit permissions)\n" + locations)
            else:
                parts.append(self.wording("implement"))
                if full and (files := writer_locations.implementation(self.cfg, self.task, allowed, manifest)):
                    parts.append("Implementation files (baseline data only, no additional edit permissions)\n"
                                 + files)
            if stage == "tests" and self.data.get("correction_reason"):
                parts.append(self.wording("tests-correction"))
                if self.progress_tests():
                    parts.append(self.wording("progress-tests"))
            elif stage == "correct":
                parts.append(self.wording("correct"))
        if stage in USER_STAGES and (found := self.scope_users()):
            parts.append(found)
        return parts

    def test_updates_wording(self, stage):
        """The approved changes of existing test lines, and what this stage does with them."""
        role = ("plan" if stage in PLAN_STAGES else "tests" if stage == "tests" else
                "review" if stage in PLAN_REVIEWS or stage == "final-review" else "implement")
        listed = "\n\n".join(f"{number}. {item['path']}: {item['reason']}"
                             + (f" (phase: {item['phase']})" if item.get("phase") else "")
                             + f"\nOld lines:\n{item['before']}\nNew lines:\n"
                             f"{item['after']}" for number, item in enumerate(self.test_updates(), start=1))
        own = {"empty": " " + self.wording("test-updates-tests-empty") if self.updates_may_suffice() else ""
               } if role == "tests" else {}
        return self.wording("test-updates", updates=listed, task=self.wording(f"test-updates-{role}", **own))

    def tests_wording(self, detail):
        security = detail["risk"] == "security" or self.task.get("kind") == "security"
        parts = [self.wording("tests-security")] if security else []
        if self.task.get("verification") == "preserve":
            return parts + [self.wording("tests-preserve")]
        if self.task.get("verification", "red") == "red":
            red, marker = self.cfg["quality"]["red"], self.task.get("red_marker")
            return parts + [self.wording(
                "tests-red", marker=marker, assertion=f" ({red['assertion']})" if "assertion" in red else "",
                example=f", e.g. {red['example'].replace('{marker}', str(marker))}" if "example" in red else "")]
        # GREEN-only: nothing is built before the implementation, so a test of new API can name it. Asking
        # for an assertion failure first pushes the writer to reflection instead.
        source = self.wording("tests-green-source-plan" if self.planned() else "tests-green-source-specification")
        return parts + [self.wording("tests-green", source=source)]

    def plan_files_context(self):
        """The planner's wording about the plan_files declaration, as one context entry."""
        tests = self.task.get("test_files") or []
        updated = self.updated_paths()
        paths = (self.data.get("refinement") or {}).get("paths", [])
        read_only = [p for p in paths if p not in tests and self.cfg["file_rules"].category(p) == "test"]
        new = [p for p in tests if self.new_test(p)]
        return {"Plan files": self.wording(
            "plan-files", read_only=", ".join(read_only) or "none",
            create=", ".join(new) or "none",
            add_tests=", ".join(p for p in tests if p not in updated and p not in new) or "none",
            change_tests=", ".join(p for p in tests if p in updated) or "none",
            implementation_files=", ".join(self.task.get("implementation_files") or []) or "none")}

    def route_context(self):
        """How the approved task is verified, for those who plan it and those who review the plan."""
        if self.task.get("verification") == "preserve":
            return {"Verification": self.wording("route-preserve")}
        if not self.red_route():
            return {"Verification": self.wording("route-green")}
        return {"Verification": self.wording("route-red", suite=self.task["red_suite"])}

    def review_context(self, stage, role):
        """The context of one plan review. A rereview also gets the earlier plan and this role's own blocking findings.

        A state without the saved data (an earlier version) and the first review get the route alone."""
        return {**self.route_context(), **self.earlier_context(stage, role)}

    def earlier_context(self, stage, role):
        """The earlier plan and this role's own blocking findings of a rereview; empty for any other stage or state."""
        earlier = self.data.get(REREVIEW_EARLIER)
        if stage != "rereview" or not earlier or not earlier.get("plan"):
            return {}
        found = (earlier.get("findings") or {}).get(role) or []
        return {EARLIER_INSTRUCTION: self.wording("rereview-earlier"),
                EARLIER_PLAN: self.read_artifact(earlier["plan"]),
                EARLIER_FINDINGS: "\n".join(f"- {text}" for text in found) or NO_EARLIER_FINDINGS}

    def consolidation_context(self, reports):
        """The independent reports in role order, so the prompt does not depend on which reviewer finished first."""
        return {f"Independent report {role}": reports[role] for role in reports}
