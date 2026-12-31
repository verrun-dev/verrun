"""PlanRound for the task workflow."""
from . import openapi
from .call_budget import Unauthorized
from .contract import acceptance
from .core import Blocked, derived_owner, require
from .corrections import NO_CORRECTION
from .intake import unapproved_modified_files, unapproved_new_files, changed_existing_test_lines, plan_file_conflicts
from .plan_scope import EvidenceConflict, PlanConflict
from .rules import blocking_findings, shown_finding
from .workflow_context import REREVIEW_EARLIER

TEST_LINES_RULE = ("The test writer only adds lines to existing test files and keeps every existing test line "
                   "unchanged, so it cannot carry out this plan.")


class PlanRound:
    def stop_for_decisions(self, reviews, what="plan review"):
        """An automatic run can address technical findings only. Manual runs may revise a mixed report."""
        found = [(role, item) for role in self.review_roles() if role in reviews
                 for item in blocking_findings(reviews[role])]
        decisions = [(role, {**item, "origin": "decision"}) for role, item in found if self.needs_owner(role, item)]
        if not decisions:
            return
        if not self.auto and (len(decisions) < len(found) or any(
                review["verdict"] != "APPROVED" and not blocking_findings(review) for review in reviews.values())):
            return
        listing = "; ".join(f"[{role}: {shown_finding(item)}]" for role, item in decisions)
        raise Blocked(f"The {what} has blocking finding(s) that only the owner can settle: {listing}. No plan "
                      f"revision was started or counted and no model call was made.\n{self.owner_next()}")

    def needs_owner(self, role, item):
        """A repeated finding comes back as unresolved. The registry still knows that only the owner can settle it."""
        if item.get("origin") != "unresolved":
            return item.get("origin") == "decision"
        entries = self.data.get("finding_registry", {}).get("plan", {}).get(role, {}).get("entries", [])
        return any(
            entry["text"] == item["text"] and entry["status"] == "open" and entry.get("origin") == "decision"
            for entry in entries)

    def stop_on_contradiction(self, reviews):
        """Stops the task for the owner when the plan is byte for byte the plan of the round before and a reviewer
        repeats one of their own blocking findings. Nothing is started, counted or called."""
        earlier = self.data.get(REREVIEW_EARLIER)
        if not earlier or (earlier.get("plan") or {}).get("sha256") != self.data["plan"]["sha256"]:
            return
        found = [(role, item) for role in self.review_roles() if role in reviews
                 for item in blocking_findings(reviews[role])
                 if item["text"] in ((earlier.get("findings") or {}).get(role) or [])]
        if not found:
            return
        listing = "; ".join(f"[{role}: {shown_finding(item)}]" for role, item in found)
        raise Blocked(f"The plan is identical to the one before and a reviewer repeats the finding: {listing}. "
                      f"This is a contradiction the planner cannot resolve. No plan revision was started or "
                      f"counted and no model call was made.\n{self.owner_next()}")

    def require_plan_in_scope(self):
        """Stops a plan that creates or modifies a file outside the approved scope, or that replaces or removes
        existing test lines, before any reviewer is called."""
        self.check_plan(self.read_artifact(self.data["plan"]), self.declared_files())

    def check_plan(self, plan, declared, way=""):
        """The same stop for any plan text and declaration. way: a way on that is named before the others."""
        tests, implementation = self.task.get("test_files") or [], self.task.get("implementation_files") or []
        approved = [*tests, *implementation]
        if issue := acceptance.plan_problem(self.cfg, self.task, plan, self.data.get("external_evidence"),
                                            baseline=self.data.get("baseline")):
            raise EvidenceConflict(issue, way)
        if declared is not None:
            self.stop_on_declared_files(declared, tests, implementation, approved, way)
            return
        for verb, find in (("creates", unapproved_new_files), ("modifies", unapproved_modified_files)):
            if outside := find(self.root, plan, approved):
                shown = ["".join(c if c.isprintable() else "?" for c in path[:200]) for path in outside]
                raise PlanConflict(
                    f"The plan {verb} {', '.join(shown)}, which {'is' if len(outside) == 1 else 'are'} not among the "
                    f"files approved for this task ({', '.join(approved) or 'none'}).", way,
                    f"Add {'it' if len(outside) == 1 else 'them'} to the scope in the specification and run "
                    f"approve {self.task['id']} --baseline, or cancel the task.")
        changed = [path for path in changed_existing_test_lines(self.root, plan, tests) if not self.test_updates(path)
                   and path not in self.task.get("delete_files", ())]
        if changed:
            shown = ["".join(c if c.isprintable() else "?" for c in path[:200]) for path in changed]
            raise PlanConflict(f"The plan replaces or removes existing test lines in {', '.join(shown)}. "
                               f"{TEST_LINES_RULE}", way, self.test_lines_ways())

    def test_lines_ways(self):
        key = self.task["id"]
        return ("For existing test lines: either say in the specification which of them must change and run "
                f"approve {key} --baseline, so that a new refinement lists the exact lines for your approval, or make "
                f"the small test change in a commit of your own and run approve {key} --baseline, or change the specification so the plan only adds tests and run "
                f"approve {key} --baseline, or cancel the task.")

    def stop_on_declared_files(self, declared, tests, implementation, approved, way=""):
        """Stops, naming every conflict of the plan's declaration in one message, before any reviewer is called."""
        if any(openapi.writable(self.cfg, entry["path"]) and entry["change"] != "modify" for entry in declared):
            raise PlanConflict("OpenAPI contracts require a modify plan with exact anchors.", way)
        outside, test_lines, empty = plan_file_conflicts(self.root, declared, tests, implementation,
                                                         {item["path"] for item in self.test_updates()}
                                                         | set(self.task.get("delete_files", ())))
        if not (outside or test_lines or empty):
            return
        shown = lambda paths: ", ".join("".join(c if c.isprintable() else "?" for c in path[:200]) for path in paths)
        key, reasons, ways = self.task["id"], [], []
        if outside:
            many = len(outside) > 1
            owners = [f"{shown([path])} is written by derived {owner}" for path in outside
                      if (owner := derived_owner(self.cfg, path))]
            reasons.append(f"The plan declares {shown(outside)}, which {'are' if many else 'is'} not among the files "
                           f"approved for this task ({', '.join(approved) or 'none'})."
                           + (f" {'; '.join(owners)}: declare the files it follows from instead." if owners else ""))
            ways.append(f"For files outside the scope: add {'them' if many else 'it'} to the scope in the "
                        f"specification and run approve {key} --baseline, or cancel the task.")
        if test_lines:
            reasons.append(f"The plan declares a change to existing test lines in {shown(test_lines)}. {TEST_LINES_RULE}")
            ways.append(self.test_lines_ways())
        if empty:
            reasons.append("The plan declares no file it writes.")
            ways.append(f"For the empty declaration: change the specification or the plan input, then run "
                        f"approve {key} --baseline, or cancel the task.")
        raise PlanConflict(" ".join(reasons), way, *ways)

    def declared_files(self):
        """The files the current plan declares, or None without a declaration that belongs to this plan."""
        record, plan = self.data.get("plan_files"), self.data.get("plan")
        if not record or not plan or record.get("plan_sha256") != plan.get("sha256"):
            return None
        return record["files"]

    def set_plan(self, item):
        self.data["plan"] = item["artifact"]
        if item.get("plan_files") is None:
            self.data.pop("plan_files", None)
        else:
            self.data["plan_files"] = {"plan_sha256": item["artifact"]["sha256"], "files": item["plan_files"]}
        self.write_context()
        self.data["approvals"].pop("plan", None)
        self.data["approvals"].pop("final", None)
        self.data["reviews"].pop("rereview", None)
        self.data.pop("plan_review_round", None)
        self.data.pop(REREVIEW_EARLIER, None)

    def review_plan(self):
        round_name = self.data["review_round"]
        reviews = self.reviews(round_name)
        if all(r["verdict"] == "APPROVED" for r in reviews.values()):
            if round_name == "review":
                self.data["plan_review_round"] = round_name
            count = "Both" if len(reviews) == 2 else f"All {len(reviews)}"
            self.state.move("PLAN_APPROVAL_REQUIRED", f"{count} independent reviews approve the current plan")
        else:
            self.stop_outside_scope([item for review in reviews.values() for item in blocking_findings(review)],
                                    "plan review")
            self.stop_for_decisions(reviews)
            at_limit = self.data["plan_revisions"] >= 1 + self.cfg["verrun"]["max_correction_iterations"]
            if not at_limit:
                self.stop_on_contradiction(reviews)
            self.data["consolidation_from"] = round_name
            found = [item for review in reviews.values() for item in review.get("findings") or []]
            if at_limit:
                self.say_findings(found, NO_CORRECTION)
            else:
                self.say_findings(found, "the orchestrator revises the plan", "consolidate", "orchestrator")
            self.state.move("CHANGES_REQUIRED", "Reconcile independent findings into the revised plan")

    def revise_plan(self):
        # Before the revision limit: a finding no writer may fix is the owner's to settle, not a limit stop.
        reviews = self.current_reviews(self.data["consolidation_from"])
        self.stop_outside_scope([item for review in reviews.values() for item in blocking_findings(review)],
                                "plan review")
        # Findings only the owner can settle also come before the limit: no revision can resolve them.
        self.stop_for_decisions(reviews)
        require(self.data["plan_revisions"] < 1 + self.cfg["verrun"]["max_correction_iterations"],
                "Plan revision limit reached")
        require(set(reviews) == set(self.review_roles()), "Missing independent reports for consolidation")
        self.stop_on_contradiction(reviews)
        context = self.consolidation_context({role: self.correction_reason(reviews[role], notes=True)
                                              for role in self.review_roles()})
        wanting = [role for role in self.review_roles() if reviews[role]["verdict"] != "APPROVED"]
        earlier = self.previous_review_inputs(reviews)
        context = {**context, **self.route_context(), **self.plan_files_context()}
        saved = False
        revision = self.data["plan_revisions"] + 1
        ask = revision >= 2 and self.confirm_revision is not None
        if self.call_limit is not None or ask:
            # The consolidation (none when it is saved), then one rereview per plan reviewer: all or nothing.
            binding = {**self.binding(diff=False), "stage": "consolidate"}
            saved = self.saved_call("consolidate", "orchestrator", self.model_for("orchestrator"), binding,
                                    (), context)[3]
        self.keep_round((0 if saved else 1) + len(self.review_roles()))
        if ask and not saved:
            # In manual mode a request for extra calls already covers the revision and its reviews.
            # Only a prepaid revision needs its own question.
            extra = (self.beyond_approved([self.call("consolidate", "orchestrator")])[1]
                     if self.data.get("model_calls") is not None else [])
            if not extra and not self.timer.confirm_extra_calls(
                    lambda: self.confirm_revision(revision, len(self.review_roles()))):
                raise Unauthorized(f"Plan revision {revision} awaits your approval")
        self.set_plan(self.invoke("consolidate", "orchestrator", context=context, because=(
            (f"Plan revision {revision} · " if revision >= 2 else "") +
            f"the plan review by {' and '.join(wanting)} did not end in APPROVED; the revised plan is "
            "reviewed again")))
        self.remember_provider("orchestrator")
        self.data["plan_revisions"] += 1
        self.data[REREVIEW_EARLIER] = earlier
        self.data["review_round"] = "rereview"
        self.state.move("PLAN_READY", "Revised plan requires new independent reviews")
